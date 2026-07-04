"""制約対応ヒューリスティック.

イベント駆動の greedy 構築をランダム多スタートで繰り返し、実行可能スケジュールを高速に組み立てる
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .scenario import Leg, RoutingResult, RoutingScenario


# -------------------------------------------------- #
# レグ構築 (RoutingSolver._build_legs 相当の複製)
# -------------------------------------------------- #
def _build_legs(scn: RoutingScenario) -> tuple[list[Leg], list[list[int]]]:
    legs: list[Leg] = []
    work_legs: list[list[int]] = []
    leg_id = 0
    for w_id, work in enumerate(scn.works):
        start = work.route_start or scn.depot
        end = work.route_end or scn.depot
        locations = [start] + [sp for sp, _ in work.stages] + [end]
        ids: list[int] = []
        for i in range(len(locations) - 1):
            pick, drop = locations[i], locations[i + 1]
            legs.append(Leg(leg_id, w_id, i, pick, drop, scn.time(pick, drop)))
            ids.append(leg_id)
            leg_id += 1
        work_legs.append(ids)
    return legs, work_legs


def _analytic_lower_bounds(scn: RoutingScenario, legs: list[Leg], work_legs: list[list[int]]) -> dict[str, int]:
    """解析的下界"""
    H = scn.handling_time
    n_amr = scn.amr_count

    # machine_load: spot毎に(加工時間+2H)を集計して最大
    load: dict[str, int] = {}
    for work in scn.works:
        for spot, ptime in work.stages:
            load[spot] = load.get(spot, 0) + ptime + 2 * H
    machine_load = max(load.values()) if load else 0

    # job_path: ワーク毎の直列長
    job_path = 0
    for w_idx, work in enumerate(scn.works):
        s = sum(p for _, p in work.stages)
        s += sum(legs[lid].drive_time + 2 * H for lid in work_legs[w_idx])
        job_path = max(job_path, s)

    # amr_busy: 全レグの AMR 占有合計を m 台で割った切り上げ
    phi = sum(leg.drive_time + 2 * H for leg in legs)
    amr_busy = math.ceil(phi / n_amr) if n_amr > 0 else phi

    components = {"machine_load": machine_load, "job_path": job_path, "amr_busy": amr_busy}

    # battery_amr: バッテリー有効時
    # 全レグの λ 合計を容量 C で割った切り上げが必要な最低充電回数の下界 min_charges
    # 各充電は充電時間 ct を要するので, min_charges * ct を全 AMR で分割した切り上げが充電時間の下界
    if scn.enable_battery and scn.battery_capacity > 0 and scn.charge_time > 0:
        total_lam = sum(leg.drive_time for leg in legs)
        chargeable = max(0, total_lam - scn.battery_capacity * n_amr)
        min_charges = math.ceil(chargeable / scn.battery_capacity) if chargeable > 0 else 0
        battery_amr = amr_busy + math.ceil(min_charges * scn.charge_time / n_amr)
        components["min_charges"] = min_charges
        components["battery_amr"] = battery_amr

    combined = max(
        components[k2] for k2 in ("machine_load", "job_path", "amr_busy", "battery_amr") if k2 in components
    )
    components["combined"] = combined
    return components


# -------------------------------------------------- #
# イベント駆動 greedy シミュレータ
# -------------------------------------------------- #
@dataclass(frozen=True)
class _Candidate:
    """この時点でスケジュール可能な次の1レグ候補.

    バッテリー無効時は charge_before=False / soc_*=None のまま使う。有効時は
    同じ (work, seq, amr) の組に対して「直行」「充電迂回」の最大 2 候補が
    並行して生成されうる
    """

    work_id: int
    seq: int
    leg_id: int
    amr: int
    pickup: int
    dropoff: int
    is_arrival: bool  # True: 機械へ搬入するレグ (seq < n_stages)
    charge_before: bool = False
    soc_pick: Optional[int] = None
    soc_drop: Optional[int] = None
    charge_start: Optional[int] = None  # charge_before=True のときの充電開始時刻
    changed_hand: bool = False  # このレグの前に station へ寄ってハンドを持ち替えたか

    # --- 優先規則用の特徴量 (生成時に算出; 実行可能性判定には無関係) ---
    deadhead: int = 0  # pick に着くまでの空走(非積載)時間. ハンド/充電の寄り道は含むが hct/ct は除く
    wait_for_work: int = 0  # 積地で部品が用意されるのを待つ時間
    wait_for_machine: int = 0  # 搬入先機械が空くのを待つ時間
    remaining_work: int = 0  # このレグ以降のワーク残作業(走行+加工). 大きいほど先に進めたい
    frees_machine: bool = False  # このレグの積込で直前機械(stage seq-1)を解放するか
    target_machine_load: int = 0  # 搬入先機械の総負荷. 混雑機械ほど大


PriorityKey = Callable[[_Candidate], tuple]


# -------------------------------------------------- #
# 優先規則 (名前付き線形スコア)
# -------------------------------------------------- #
@dataclass(frozen=True)
class PriorityWeights:
    """線形スコアの重み. すべて加法で, 符号が「優先の向き」を表す.

    スコアは秒スケールで, 値が小さい候補ほど優先される (min で選ぶ)。
    - dropoff / deadhead / wait_* : 小さいほど良い → 正の重み
    - remaining_work / target_machine_load : 大きいほど先に着手したい → 負の重み
    - frees_machine : 機械を解放できる候補を優先したい → 負の重み (秒換算の大きさ)
    - charge_penalty / hand_penalty : 充電迂回 / 持ち替えを後回しにしたい → 正の重み (秒)
    """

    dropoff: float = 1.0
    deadhead: float = 0.0
    wait_for_work: float = 0.0
    wait_for_machine: float = 0.0
    remaining_work: float = 0.0
    target_machine_load: float = 0.0
    frees_machine: float = 0.0  # frees_machine=True の候補に加算する値 (優先するなら負)
    charge_penalty: float = 0.0  # charge_before=True の候補に加算する値
    hand_penalty: float = 0.0  # changed_hand=True の候補に加算する値


def _score(c: _Candidate, w: PriorityWeights) -> float:
    """候補の線形スコア (小さいほど優先)."""
    return (
        w.dropoff * c.dropoff
        + w.deadhead * c.deadhead
        + w.wait_for_work * c.wait_for_work
        + w.wait_for_machine * c.wait_for_machine
        + w.remaining_work * c.remaining_work
        + w.target_machine_load * c.target_machine_load
        + (w.frees_machine if c.frees_machine else 0.0)
        + (w.charge_penalty if c.charge_before else 0.0)
        + (w.hand_penalty if c.changed_hand else 0.0)
    )


def _build_rules(scn: RoutingScenario) -> dict[str, PriorityWeights]:
    """名前付き優先規則. いずれも dropoff(ECT) を土台に1つの観点を足したもの.

    ブール特徴の重みはシナリオの時間スケール (H / hct / ct) で秒換算し, dropoff と
    大きさを揃える。
    """
    H = scn.handling_time
    hct = scn.hand_change_time or 1
    ct = scn.charge_time or 1
    return {
        "ect": PriorityWeights(dropoff=1.0),  # 早く終わる候補優先 (現行ベースライン)
        "nearest": PriorityWeights(dropoff=1.0, deadhead=1.0),  # 空走の小さい候補優先 (Nearest AMR)
        "mwkr": PriorityWeights(dropoff=1.0, remaining_work=-0.5),  # 残作業の大きいワーク優先 (MWKR)
        "bottleneck": PriorityWeights(dropoff=1.0, target_machine_load=-0.4),  # 混雑機械へ向かうワーク優先
        "free_machine": PriorityWeights(dropoff=1.0, frees_machine=-(2.0 * H) - 1.0),  # 直前機械を解放する搬送優先
        "least_wait": PriorityWeights(dropoff=1.0, wait_for_machine=1.0, wait_for_work=0.5),  # 待ちの小さい候補優先
        "hand_group": PriorityWeights(dropoff=1.0, hand_penalty=float(hct)),  # ハンド交換を避ける (Hand-grouping)
        "charge_conservative": PriorityWeights(dropoff=1.0, charge_penalty=float(ct)),  # 充電迂回を避ける
    }


def _make_priority_key(
    weights: PriorityWeights,
    noise: Optional[dict[int, float]] = None,
    wbias: Optional[dict[int, float]] = None,
    charge_bias: float = 0.0,
    hand_bias: float = 0.0,
) -> PriorityKey:
    """重み + 多スタート用の揺らぎ (レグ/ワーク別ノイズ, 充電/ハンド偏り) から優先度関数を作る."""
    noise = noise or {}
    wbias = wbias or {}

    def key(c: _Candidate) -> tuple:
        s = _score(c, weights) + noise.get(c.leg_id, 0.0) + wbias.get(c.work_id, 0.0)
        if c.charge_before:
            s += charge_bias
        if c.changed_hand:
            s += hand_bias
        # 同点は「帰還レグ優先 → 早い pickup → AMR 番号」で決定的に割る
        return (s, 0 if not c.is_arrival else 1, c.pickup, c.amr)

    return key


def _earliest_charger_slot(
    charge_intervals: list[tuple[int, int]], earliest_start: int, duration: int, capacity: int
) -> int:
    """容量 capacity の充電器で earliest_start 以降に duration 分空く最早開始時刻.

    同時占有数が変化しうるのは既存区間の始端・終端の時刻だけなので, それらを
    候補点にして重なり本数を確認すれば十分
    """
    if not charge_intervals:
        return earliest_start
    # 候補点は必ず earliest_start 以上に限る. 最後の end イベント
    # (>= earliest_start のもの) で必ず overlap=0 になるのでそれ以上は不要。
    candidates = sorted(
        {earliest_start}
        | {s for s, _ in charge_intervals if s >= earliest_start}
        | {e for _, e in charge_intervals if e >= earliest_start}
    )
    for t in candidates:
        overlap = sum(1 for s, e in charge_intervals if s < t + duration and e > t)
        if overlap < capacity:
            return t
    return candidates[-1]


class _Simulator:
    """イベント駆動 greedy 前進シミュレーションの1回分.

    優先度関数に従って1レグずつ確定していく。責務を次の3段に分けて保持する:

    - _generate_candidates: 今スケジュール可能な「レグ×AMR」候補を全列挙
      機械 blocking・SoC・ハンド交換といった実行可能性判定を候補生成の内側に
      埋め込むことで, 生成された候補はすべて実行可能
    - _commit: 選ばれた候補で状態を前進させ, 出力用の記録も残す。
    - _build_output: 記録から makespan / legs / processes を組み立てる。

    優先規則 (priority_key) は外部から `run` に渡す。バッテリー有効時は各 AMR の
    SoC を追跡し, 各候補は「直行」(SoC が足りる場合) と「充電迂回」の最大2つに分岐。
    """

    def __init__(self, scn: RoutingScenario, legs: list[Leg], work_legs: list[list[int]]):
        # --- 設定 (シミュレーション中は不変) ---
        self.scn = scn
        self.legs = legs
        self.work_legs = work_legs
        self.H = scn.handling_time
        self.n_amr = scn.amr_count
        self.n_work = len(scn.works)
        self.n_stages = [len(w.stages) for w in scn.works]
        self.total_legs = len(legs)

        self.battery = scn.enable_battery
        self.charger = scn.charger if self.battery else None
        self.C = scn.battery_capacity
        self.ct = scn.charge_time
        self.k_chargers = scn.charger_count

        self.hand_on = scn.enable_hand_change
        self.hand_station = scn.hand_station if self.hand_on else None
        self.hct = scn.hand_change_time
        self.work_hand = [w.hand for w in scn.works]  # ワーク個体 -> 必要ハンド

        # --- 優先規則用の事前計算 (シミュレーション中は不変) ---
        # spot_load: 各機械 spot の総負荷 (加工 + 2H). bottleneck ルール用
        self.spot_load: dict[str, int] = {}
        for work in scn.works:
            for spot, ptime in work.stages:
                self.spot_load[spot] = self.spot_load.get(spot, 0) + ptime + 2 * self.H
        # remaining_work[w][seq]: ワーク w の seq 以降に残る作業量 (走行+2H+加工) の接尾和. mwkr ルール用
        self.remaining_work: list[list[int]] = []
        for w in range(self.n_work):
            legs_w = work_legs[w]
            stages = scn.works[w].stages
            rem = [0] * (len(legs_w) + 1)
            for seq in range(len(legs_w) - 1, -1, -1):
                leg_cost = legs[legs_w[seq]].drive_time + 2 * self.H
                stage_cost = stages[seq][1] if seq < len(stages) else 0  # 最終帰還レグ(seq=S)に加工は無い
                rem[seq] = rem[seq + 1] + leg_cost + stage_cost
            self.remaining_work.append(rem)

        # --- 可変状態 ---
        self.amr_free = [0] * self.n_amr  # AMR が次の作業に着手可能になる時刻 (= 直前の dropoff)
        self.amr_loc = [scn.depot] * self.n_amr
        self.amr_first = [True] * self.n_amr
        self.amr_soc = [self.C] * self.n_amr if self.battery else []  # 満充電スタート
        self.amr_hand: list[Optional[str]] = [None] * self.n_amr  # 現在装着中のハンド (初回は None=未装着)

        self.work_ptr = [0] * self.n_work  # 各ワークの次にスケジュールすべきレグの seq
        self.ready_time = [0] * self.n_work  # 現レグの積地でモノが用意できる時刻

        self.machine_busy: dict[str, bool] = {}  # spot -> 現在ワークを保持中か
        self.machine_free: dict[str, int] = {}  # spot -> 次の搬入を受け付けられる時刻
        self.charge_intervals: list[tuple[int, int]] = []  # 確定済み充電区間 (容量 k で管理)

        # --- 出力用の記録 ---
        self.leg_pick: dict[int, int] = {}
        self.leg_drop: dict[int, int] = {}
        self.leg_amr: dict[int, int] = {}
        self.leg_soc_pick: dict[int, int] = {}
        self.leg_soc_drop: dict[int, int] = {}
        self.leg_charged: dict[int, bool] = {}
        self.leg_charge_arrival: dict[int, int] = {}
        self.leg_changed_hand: dict[int, bool] = {}
        self.proc: dict[tuple[int, int], tuple[int, int]] = {}

    def run(self, priority_key: PriorityKey) -> Optional[tuple[int, list[dict], list[dict]]]:
        """1レグずつ確定していく。デッドロックを検出したら None を返す。"""
        scheduled = 0
        guard = 0
        while scheduled < self.total_legs:
            guard += 1
            if guard > self.total_legs * 50 + 100:
                return None  # 進行不能 (デッドロック) とみなす

            cands = self._generate_candidates()
            if not cands:
                return None  # 候補なし = デッドロック (SoC 座礁含む)

            best = min(cands, key=priority_key)
            self._commit(best)
            scheduled += 1

        return self._build_output()

    # ---------------- 候補生成 ---------------- #
    def _generate_candidates(self) -> list[_Candidate]:
        """今スケジュール可能な候補を全列挙 (実行可能性判定を内包)."""
        cands: list[_Candidate] = []
        for w in range(self.n_work):
            seq = self.work_ptr[w]
            if seq > self.n_stages[w]:
                continue  # このワークは完了済み
            lid = self.work_legs[w][seq]
            leg = self.legs[lid]
            is_arrival = seq < self.n_stages[w]  # 機械へ搬入するレグか (最終帰還レグは False)
            if is_arrival and self.machine_busy.get(leg.drop, False):
                continue  # 搬入先の機械が空くまでこのワークは進めない

            for a in range(self.n_amr):
                cur_loc = self.scn.depot if self.amr_first[a] else self.amr_loc[a]
                deadhead = self.scn.time(cur_loc, leg.pick)
                if not self.battery:
                    self._gen_plain(cands, w, seq, lid, leg, is_arrival, a, cur_loc, deadhead)
                else:
                    self._gen_battery(cands, w, seq, lid, leg, is_arrival, a, cur_loc, deadhead)
        return cands

    def _arrival_floor(self, pickup: int, leg: Leg, is_arrival: bool) -> int:
        """搬入レグの pickup 下限 (搬入先機械が次の搬入を受け付けられる時刻から逆算)."""
        if is_arrival:
            mf = self.machine_free.get(leg.drop, 0)
            min_pickup = mf + self.H - leg.drive_time - 2 * self.H
            pickup = max(pickup, min_pickup)
        return pickup

    def _build_candidate(
        self,
        w: int,
        seq: int,
        lid: int,
        leg: Leg,
        is_arrival: bool,
        a: int,
        *,
        arrival_at_pick: int,
        deadhead: int,
        charge_before: bool = False,
        soc_pick: Optional[int] = None,
        soc_drop: Optional[int] = None,
        charge_start: Optional[int] = None,
        changed_hand: bool = False,
    ) -> _Candidate:
        """時刻 (pickup/dropoff) と優先規則用の特徴量をまとめて _Candidate を組む.

        arrival_at_pick: AMR が積地に到達できる時刻 (空走/寄り道/充電を織り込んだ後,
        部品や機械の待ちを考慮する前)。ここから待ち時間の内訳を復元する。
        """
        wait_for_work = max(0, self.ready_time[w] - arrival_at_pick)
        pre_floor = max(self.ready_time[w], arrival_at_pick)
        pickup = self._arrival_floor(pre_floor, leg, is_arrival)
        wait_for_machine = pickup - pre_floor  # _arrival_floor が押し上げた分 (>= 0)
        dropoff = pickup + leg.drive_time + 2 * self.H
        return _Candidate(
            w,
            seq,
            lid,
            a,
            pickup,
            dropoff,
            is_arrival,
            charge_before=charge_before,
            soc_pick=soc_pick,
            soc_drop=soc_drop,
            charge_start=charge_start,
            changed_hand=changed_hand,
            deadhead=deadhead,
            wait_for_work=wait_for_work,
            wait_for_machine=wait_for_machine,
            remaining_work=self.remaining_work[w][seq],
            frees_machine=seq >= 1,
            target_machine_load=self.spot_load.get(leg.drop, 0) if is_arrival else 0,
        )

    def _gen_plain(
        self,
        cands: list[_Candidate],
        w: int,
        seq: int,
        lid: int,
        leg: Leg,
        is_arrival: bool,
        a: int,
        cur_loc: str,
        deadhead: int,
    ) -> None:
        """バッテリー無効時の候補 (ハンド交換を考慮)."""
        req_hand = self.work_hand[w]
        # 初回装着は無料 / ハンド一致 / 機能無効 → 通常デッドヘッド。
        # 不一致なら station へ寄り道して持ち替える (強制; 一致時は寄り道不可)。
        if not self.hand_on or self.amr_first[a] or self.amr_hand[a] == req_hand:
            travel_to_pick = deadhead
            empty_travel = deadhead
            changed = False
        else:
            assert self.hand_station is not None  # hand_on=True では validate() で保証
            to_station = self.scn.time(cur_loc, self.hand_station)
            from_station = self.scn.time(self.hand_station, leg.pick)
            travel_to_pick = to_station + self.hct + from_station
            empty_travel = to_station + from_station  # 空走は寄り道込み. 持ち替え hct は走行では無いので除く
            changed = True
        cands.append(
            self._build_candidate(
                w,
                seq,
                lid,
                leg,
                is_arrival,
                a,
                arrival_at_pick=self.amr_free[a] + travel_to_pick,
                deadhead=empty_travel,
                changed_hand=changed,
            )
        )

    def _gen_battery(
        self,
        cands: list[_Candidate],
        w: int,
        seq: int,
        lid: int,
        leg: Leg,
        is_arrival: bool,
        a: int,
        cur_loc: str,
        deadhead: int,
    ) -> None:
        """バッテリー有効時の候補: 直行 / 充電迂回 の最大2候補."""
        soc = self.amr_soc[a]

        # 直行: 空走 + 積載走行を賄えるなら生成
        if soc - deadhead - leg.drive_time >= 0:
            cands.append(
                self._build_candidate(
                    w,
                    seq,
                    lid,
                    leg,
                    is_arrival,
                    a,
                    arrival_at_pick=self.amr_free[a] + deadhead,
                    deadhead=deadhead,
                    charge_before=False,
                    soc_pick=soc - deadhead,
                    soc_drop=soc - deadhead - leg.drive_time,
                )
            )

        # 充電迂回: 始発レグ (満充電発) は対象外.
        if not self.amr_first[a]:
            assert self.charger is not None  # battery=True では validate() で保証
            to_charger = self.scn.time(cur_loc, self.charger)
            if soc - to_charger < 0:
                return  # 充電器まで届かない
            from_charger = self.scn.time(self.charger, leg.pick)
            if self.C - from_charger - leg.drive_time < 0:
                return  # 満充電でも 充電器→積地→荷降ろし を賄えない → 充電しても無意味 (負 SoC 候補を排除)
            earliest_arr = self.amr_free[a] + to_charger
            charge_start = _earliest_charger_slot(self.charge_intervals, earliest_arr, self.ct, self.k_chargers)
            cands.append(
                self._build_candidate(
                    w,
                    seq,
                    lid,
                    leg,
                    is_arrival,
                    a,
                    arrival_at_pick=charge_start + self.ct + from_charger,
                    deadhead=to_charger + from_charger,
                    charge_before=True,
                    soc_pick=self.C - from_charger,
                    soc_drop=self.C - from_charger - leg.drive_time,
                    charge_start=charge_start,
                )
            )

    # ---------------- 状態遷移 ---------------- #
    def _commit(self, best: _Candidate) -> None:
        """選ばれた候補で状態を前進させ, 出力用の記録を残す."""
        leg = self.legs[best.leg_id]

        self.leg_pick[best.leg_id] = best.pickup
        self.leg_drop[best.leg_id] = best.dropoff
        self.leg_amr[best.leg_id] = best.amr
        self.amr_free[best.amr] = best.dropoff
        self.amr_loc[best.amr] = leg.drop
        self.amr_first[best.amr] = False

        if self.hand_on:
            self.amr_hand[best.amr] = self.work_hand[best.work_id]  # 装着ハンドを更新
            self.leg_changed_hand[best.leg_id] = best.changed_hand

        if self.battery:
            # 生成元 (直行/充電迂回) いずれの分岐でも soc_pick/soc_drop は必ず設定済み
            assert best.soc_pick is not None and best.soc_drop is not None
            self.amr_soc[best.amr] = best.soc_drop
            self.leg_soc_pick[best.leg_id] = best.soc_pick
            self.leg_soc_drop[best.leg_id] = best.soc_drop
            self.leg_charged[best.leg_id] = best.charge_before
            if best.charge_before:
                assert best.charge_start is not None
                self.charge_intervals.append((best.charge_start, best.charge_start + self.ct))
                self.leg_charge_arrival[best.leg_id] = best.charge_start

        if best.is_arrival:
            self.machine_busy[leg.drop] = True
            ptime = self.scn.works[best.work_id].stages[best.seq][1]
            pend = best.dropoff + ptime
            self.proc[(best.work_id, best.seq)] = (best.dropoff, pend)
            self.ready_time[best.work_id] = pend
        else:
            self.ready_time[best.work_id] = best.dropoff  # 最終帰還レグ完了

        if best.seq >= 1:
            # 直前の機械 (stage seq-1) を積込完了時点で解放
            src_spot = self.scn.works[best.work_id].stages[best.seq - 1][0]
            self.machine_busy[src_spot] = False
            self.machine_free[src_spot] = best.pickup + self.H

        self.work_ptr[best.work_id] += 1

    # ---------------- 結果整形 ---------------- #
    def _build_output(self) -> tuple[int, list[dict], list[dict]]:
        legs_out = []
        for leg in self.legs:
            row = {
                "leg": leg.leg_id,
                "work": leg.work_id,
                "idx": leg.seq,
                "from": leg.pick,
                "to": leg.drop,
                "amr": self.leg_amr[leg.leg_id],
                "pickup": self.leg_pick[leg.leg_id],
                "dropoff": self.leg_drop[leg.leg_id],
            }
            if self.battery:
                row["soc_pick"] = self.leg_soc_pick[leg.leg_id]
                row["soc_drop"] = self.leg_soc_drop[leg.leg_id]
                row["charged_before"] = self.leg_charged[leg.leg_id]
                if row["charged_before"]:
                    row["charge_arrival"] = self.leg_charge_arrival[leg.leg_id]
            if self.hand_on:
                row["hand"] = self.work_hand[leg.work_id]
                row["changed_hand"] = self.leg_changed_hand[leg.leg_id]
            legs_out.append(row)

        proc_out = [
            {"work": w, "stage": t, "spot": self.scn.works[w].stages[t][0], "start": s, "end": e}
            for (w, t), (s, e) in self.proc.items()
        ]
        makespan = max(self.leg_drop[self.work_legs[w][-1]] for w in range(self.n_work))
        return makespan, legs_out, proc_out


def _simulate(
    scn: RoutingScenario,
    legs: list[Leg],
    work_legs: list[list[int]],
    priority_key: PriorityKey,
) -> Optional[tuple[int, list[dict], list[dict]]]:
    """1回分の greedy 前進シミュレーション (`_Simulator.run` の薄いラッパ)."""
    return _Simulator(scn, legs, work_legs).run(priority_key)


# -------------------------------------------------- #
# ソルバ本体
# -------------------------------------------------- #
class HeuristicSolver:
    """ランダム多スタート greedy 構築による近似ソルバ."""

    def __init__(self, scenario: RoutingScenario):
        self.scenario = scenario
        self.scenario.validate()
        # TODO: 搭載量の制限を調整する
        if scenario.capacity != 1:
            raise NotImplementedError("heuristic はcapacity=1 のみ対応")
        self.legs, self.work_legs = _build_legs(scenario)
        self._lower_bounds = _analytic_lower_bounds(scenario, self.legs, self.work_legs)
        self._rules = _build_rules(scenario)

    def available_rules(self) -> list[str]:
        """利用可能な優先規則名の一覧."""
        return list(self._rules)

    def solve(
        self,
        *,
        time_limit: Optional[float] = None,
        num_search_workers: int = 8,  # RoutingSolver とのインターフェース互換用. 未使用 (単一スレッド)
        log_search_progress: bool = False,
        seed: int = 0,
        rule: Optional[str] = None,  # 単一の優先規則に固定する (None なら多スタートで無作為に選ぶ)
    ) -> RoutingResult:
        del num_search_workers  # 互換性のためのみ受理
        if rule is not None and rule not in self._rules:
            raise ValueError(f"未知の優先規則 {rule!r} (利用可能: {sorted(self._rules)})")
        budget = time_limit if time_limit is not None else 10.0
        rng = random.Random(seed)
        rule_names = list(self._rules)
        n_leg = len(self.legs)
        n_work = len(self.scenario.works)
        battery = self.scenario.enable_battery
        hand_change = self.scenario.enable_hand_change

        best_ms: Optional[int] = None
        best_legs: Optional[list[dict]] = None
        best_proc: Optional[list[dict]] = None
        iters = 0

        t0 = time.perf_counter()
        while time.perf_counter() - t0 < budget:
            iters += 1
            if iters == 1:
                # 1 回目はノイズなしで決定的なベースライン (rule 指定が無ければ ECT)
                chosen = rule if rule is not None else "ect"
                weights = self._rules[chosen]
                noise: dict[int, float] = {}
                wbias: dict[int, float] = {}
                charge_bias = 0.0
                hand_bias = 0.0
            else:
                # 以降は優先規則を無作為に選び (rule 指定時は固定), 揺らぎを足して多スタート
                chosen = rule if rule is not None else rng.choice(rule_names)
                weights = self._rules[chosen]
                scale = rng.choice([50, 150, 400, 800])
                wscale = rng.choice([0, 100, 300])
                noise = {lid: rng.uniform(-scale, scale) for lid in range(n_leg)}
                wbias = {w: rng.uniform(-wscale, wscale) for w in range(n_work)}
                # 充電積極性: 負なら早め充電を好む, 正なら直行を好む (両側を多スタートで試す)
                charge_bias = rng.uniform(-1.0, 1.0) * self.scenario.charge_time if battery else 0.0
                # ハンド交換忌避度: 正なら交換を伴う候補を後回しにする (交換の連鎖を減らす方向)
                hand_bias = rng.uniform(-1.0, 1.0) * self.scenario.hand_change_time if hand_change else 0.0

            key = _make_priority_key(weights, noise, wbias, charge_bias, hand_bias)
            out = _simulate(self.scenario, self.legs, self.work_legs, key)
            if out is None:
                continue
            ms, legs_out, proc_out = out
            if best_ms is None or ms < best_ms:
                best_ms, best_legs, best_proc = ms, legs_out, proc_out

            if log_search_progress:
                print(f"[heuristic] iter={iters} rule={chosen} makespan={ms} best={best_ms}")

        runtime = time.perf_counter() - t0
        if best_ms is None:
            return RoutingResult(
                "NO_SOLUTION_FOUND",
                None,
                None,
                None,
                runtime,
                lower_bounds=self._lower_bounds,
            )

        assert best_legs is not None and best_proc is not None  # best_ms と同時に代入される不変条件

        bound = float(self._lower_bounds["combined"])
        gap = (best_ms - bound) / max(1, abs(best_ms))
        return RoutingResult(
            "FEASIBLE",
            best_ms,
            bound,
            gap,
            runtime,
            lower_bounds=self._lower_bounds,
            legs=best_legs,
            processes=best_proc,
        )
