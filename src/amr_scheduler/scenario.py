"""データモデル(入力シナリオ・レグ・結果). CP-SAT には依存しない."""

from dataclasses import dataclass, field
from typing import Optional


# -------------------------------------------------- #
# シナリオ定義
# -------------------------------------------------- #
@dataclass(frozen=True)
class WorkType:
    """ワーク種別.

    - stages: (機械spot, 加工時間[s]) の順序列
    - route_start: ワークの入口スポット (None なら depot)
    - route_end: ワークの出口スポット (None なら depot). ここで完了したら AMR は
      depot に帰らずレグ列は終わる。makespan は最終レグ (stage_S → route_end)
      の荷降ろし完了時刻で測る。
    - hand: このワークを運ぶのに必要なグリッパ種. AMR が直前と違う hand を
      運ぶ前にハンド交換ステーションへ寄る. 既定 "default" のままなら
      全ワーク同一ハンドとなり交換は一切発生しない。
    """

    name: str
    stages: tuple[tuple[str, int], ...]
    route_start: Optional[str] = None
    route_end: Optional[str] = None
    hand: str = "default"


@dataclass(frozen=True)
class Leg:
    """運送タスク(e.g. ワークwを地点pから地点qへ運ぶ)"""

    leg_id: int  # レグのID
    work_id: int  # 　ワーク個体ID
    seq: int  # ワーク内のレグ番号(0..S)
    pick: str  # 積み地点
    drop: str  # 降ろし地点
    drive_time: int  # 積載走行時間


@dataclass
class RoutingScenario:
    # トポロジ
    spots: list[str]  # 全スポット
    travel: dict[tuple[str, str], int]  # spot間移動時間[s](有向; a→bとb→aを別登録)
    depot: str  # AMR始点

    # ワーク
    works: list[WorkType]  # 個体ごとに1要素(同一種の重複可)

    # AMR
    amr_count: int
    capacity: int  # 積載量

    # ハンドリング
    handling_time: int  # 積み下ろしのハンドリング時間[s]. 現時点では同一タイム想定

    # バッテリー
    enable_battery: bool = False
    charger: Optional[str] = None  # 充電器spot
    charger_count: int = 1  # 同時に充電できる台数
    battery_capacity: int = 0  # 満充電で走れる移動時間[s](= エネルギー単位)
    charge_time: int = 0  # 1回の充電所要時間(現時点では固定時間で表現)

    # ハンドチェンジ
    enable_hand_change: bool = False
    hand_station: Optional[str] = None  # ハンド交換ステーションspot
    hand_change_time: int = 0  # 1回の持ち替え所要時間[s]

    # 移動時間(有向). 同一スポットは0, 未定義は例外
    def time(self, a: str, b: str) -> int:
        if a == b:
            return 0
        if (a, b) in self.travel:
            return self.travel[(a, b)]
        raise KeyError(f"travel({a}, {b})が未定義")

    def validate(self) -> None:
        """シナリオの不変条件を検査. 違反は全件まとめて ValueError を送出.

        build() の前に呼ぶ想定
        travel は有向なので, 関与スポット間の両方向が揃っているかを確認する。
        """
        errs: list[str] = []

        # --- 基本パラメータ ---
        if self.depot not in self.spots:
            errs.append(f"depot {self.depot!r} が spots に無い")
        if len(self.spots) != len(set(self.spots)):
            errs.append("spots に重複がある")
        if self.amr_count < 1:
            errs.append(f"amr_count は1以上が必要(現在 {self.amr_count})")
        if self.capacity < 1:
            errs.append(f"capacity は1以上が必要(現在 {self.capacity})")
        if self.handling_time < 0:
            errs.append(f"handling_time は0以上が必要(現在 {self.handling_time})")
        if not self.works:
            errs.append("works が空")

        # --- ワークの工程 ---
        for w, work in enumerate(self.works):
            if not work.stages:
                errs.append(f"works[{w}]({work.name}) の stages が空")
            for s, (spot, ptime) in enumerate(work.stages):
                if spot not in self.spots:
                    errs.append(f"works[{w}].stages[{s}] の spot {spot!r} が spots に無い")
                if ptime < 0:
                    errs.append(f"works[{w}].stages[{s}] の加工時間が負({ptime})")
            if work.route_start is not None and work.route_start not in self.spots:
                errs.append(f"works[{w}].route_start {work.route_start!r} が spots に無い")
            if work.route_end is not None and work.route_end not in self.spots:
                errs.append(f"works[{w}].route_end {work.route_end!r} が spots に無い")

        # --- 関与スポット集合(travel が要るのはここの間) ---
        relevant = {self.depot}
        relevant |= {spot for work in self.works for (spot, _) in work.stages}
        for work in self.works:
            if work.route_start is not None:
                relevant.add(work.route_start)
            if work.route_end is not None:
                relevant.add(work.route_end)

        # --- バッテリー ---
        if self.enable_battery:
            if self.charger is None:
                errs.append("enable_battery=True だが charger が None")
            elif self.charger not in self.spots:
                errs.append(f"charger {self.charger!r} が spots に無い")
            else:
                relevant.add(self.charger)
            if self.battery_capacity <= 0:
                errs.append(f"battery_capacity は正が必要(現在 {self.battery_capacity})")
            if self.charge_time < 0:
                errs.append(f"charge_time は0以上が必要(現在 {self.charge_time})")
            if self.charger_count < 1:
                errs.append(f"charger_count は1以上が必要(現在 {self.charger_count})")

        # --- ハンドチェンジ ---
        if self.enable_hand_change:
            if self.hand_station is None:
                errs.append("enable_hand_change=True だが hand_station が None")
            elif self.hand_station not in self.spots:
                errs.append(f"hand_station {self.hand_station!r} が spots に無い")
            else:
                relevant.add(self.hand_station)  # station への/からの寄り道で travel が要る
            if self.hand_change_time < 0:
                errs.append(f"hand_change_time は0以上が必要(現在 {self.hand_change_time})")
            # TODO: バッテリーとの同時有効化は SoC を寄り道経路に通す結合モデルが要るため未対応.
            if self.enable_battery:
                errs.append("enable_battery と enable_hand_change の同時有効化は現バージョン未対応")

        # ハンドが複数種あるのに機能無効だと, 実機で持ち替えが要るのに解が無視する
        # (= silent hole). 契約違反として弾く。
        distinct_hands = {work.hand for work in self.works}
        if not self.enable_hand_change and len(distinct_hands) > 1:
            errs.append(
                f"works に複数のハンド種 {sorted(distinct_hands)} があるが "
                "enable_hand_change=False (持ち替えが無視されてしまう)"
            )

        # --- 移動時間: 関与スポット間の全有向ペアが登録済みか ---
        #   デッドヘッドは任意の drop→pick 間で起こりうるので全ペア要る
        for a in sorted(relevant):
            for b in sorted(relevant):
                if a != b and (a, b) not in self.travel:
                    errs.append(f"travel({a}, {b}) が未定義")

        if errs:
            raise ValueError("RoutingScenario 検証エラー:\n  - " + "\n  - ".join(errs))


# -------------------------------------------------- #
# 結果
# -------------------------------------------------- #
@dataclass
class RoutingResult:
    status: str
    makespan: Optional[int]
    best_bound: Optional[float]
    gap: Optional[float]
    runtime_s: float
    lower_bounds: dict[str, int] = field(default_factory=dict)  # machine_load / job_path / amr_busy / combined
    legs: list[dict] = field(default_factory=list)  # 搬送スケジュール
    processes: list[dict] = field(default_factory=list)  # 加工スケジュール
