"""ベンチマーク用の決定的シナリオ集.

すべて乱数を使わず座標または明示行列から構築する (完全再現可能)。各シナリオは
「どの資源/構造がボトルネックか」を1つずつ狙って設計してあり, 優先規則・探索
戦略の得手不得手を分離して観測するための計器として使う。

命名と狙い:
- amr_bottleneck        : 機械は潤沢, AMR 2台が明確な律速
- machine_bottleneck    : 全ワークが同一機械を通る (machine_load が支配)
- long_deadhead         : 工場の両翼が遠く, 担当割りを誤ると空走が爆発
- many_short_jobs       : 小さいワーク多数 (分配の質とスループット)
- few_long_jobs         : 長工程ワーク少数 (直列パスが支配, job_path が強い下界)
- hand_sensitive        : ハンド a/b が交互に並び, まとめ運びが効く
- battery_sensitive     : 容量が小さく充電のタイミング/回数が効く
- asymmetric_travel     : 一方通行レーン (逆走が極端に高コスト)
- balanced_easy         : 特筆すべきボトルネックなし (基準ケース)
- adversarial_ect       : 「早く終わるレグ優先」が機械 blocking の罠を踏む設計
"""

from __future__ import annotations

import math
from typing import Callable

from .scenario import RoutingScenario, WorkType


def _coords_travel(coords: dict[str, tuple[float, float]], speed: float = 1.0) -> dict[tuple[str, str], int]:
    """座標からユークリッド距離ベースの対称 travel を作る (決定的)."""
    travel: dict[tuple[str, str], int] = {}
    names = list(coords)
    for a in names:
        for b in names:
            if a == b:
                continue
            (ax, ay), (bx, by) = coords[a], coords[b]
            travel[(a, b)] = max(1, int(round(math.hypot(ax - bx, ay - by) / speed)))
    return travel


def amr_bottleneck() -> RoutingScenario:
    """機械 8 台に対し AMR 2 台. 搬送能力が律速."""
    coords = {"D": (0, 0), "IN": (10, 0), "OUT": (10, 30)}
    for i in range(8):
        coords[f"M{i + 1}"] = (30 + 20 * (i % 4), 10 + 20 * (i // 4))
    works = [
        WorkType(f"w{i}", ((f"M{i + 1}", 30),), route_start="IN", route_end="OUT")
        for i in range(8)
    ]
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=2, capacity=1, handling_time=10,
    )


def machine_bottleneck() -> RoutingScenario:
    """全 6 ワークが同一機械 M1 (加工150s) を通る. AMR 4台は余裕."""
    coords = {"D": (0, 0), "IN": (10, 0), "M1": (30, 10), "OUT": (10, 20)}
    works = [
        WorkType(f"w{i}", (("M1", 150),), route_start="IN", route_end="OUT")
        for i in range(6)
    ]
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=4, capacity=1, handling_time=10,
    )


def long_deadhead() -> RoutingScenario:
    """左翼 A エリアと右翼 B エリアが距離 400 離れる. 担当割りを誤ると空走地獄."""
    coords = {
        "D": (200, 0),
        "INA": (0, 10), "MA1": (0, 40), "MA2": (30, 40), "OUTA": (0, 70),
        "INB": (400, 10), "MB1": (400, 40), "MB2": (430, 40), "OUTB": (400, 70),
    }
    works = []
    for i in range(3):
        works.append(WorkType(f"a{i}", (("MA1", 40), ("MA2", 40)), route_start="INA", route_end="OUTA"))
        works.append(WorkType(f"b{i}", (("MB1", 40), ("MB2", 40)), route_start="INB", route_end="OUTB"))
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=2, capacity=1, handling_time=10,
    )


def many_short_jobs() -> RoutingScenario:
    """短工程 20 ワークを機械 4 台へ分配. 分配の質とスループット."""
    coords = {"D": (0, 0), "IN": (10, 0), "OUT": (10, 40)}
    for i in range(4):
        coords[f"M{i + 1}"] = (40, 10 * i)
    works = [
        WorkType(f"w{i}", ((f"M{i % 4 + 1}", 15),), route_start="IN", route_end="OUT")
        for i in range(20)
    ]
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=3, capacity=1, handling_time=10,
    )


def few_long_jobs() -> RoutingScenario:
    """5 工程 × 加工 200s の長尺ワーク 3 本. 直列パスが支配的."""
    coords = {"D": (0, 0), "IN": (10, 0), "OUT": (10, 50)}
    for i in range(5):
        coords[f"M{i + 1}"] = (40 + 15 * i, 25)
    chain = tuple((f"M{i + 1}", 200) for i in range(5))
    works = [WorkType(f"w{i}", chain, route_start="IN", route_end="OUT") for i in range(3)]
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=2, capacity=1, handling_time=10,
    )


def hand_sensitive() -> RoutingScenario:
    """ハンド a/b のワークが交互に並ぶ. まとめ運び (同ハンド連続) が効く."""
    coords = {"D": (0, 0), "IN": (10, 0), "OUT": (10, 40), "HS": (25, 20)}
    for i in range(4):
        coords[f"M{i + 1}"] = (50, 12 * i)
    works = [
        WorkType(
            f"w{i}", ((f"M{i % 4 + 1}", 40),),
            route_start="IN", route_end="OUT", hand="a" if i % 2 == 0 else "b",
        )
        for i in range(8)
    ]
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=2, capacity=1, handling_time=10,
        enable_hand_change=True, hand_station="HS", hand_change_time=90,
    )


def battery_sensitive() -> RoutingScenario:
    """容量 200 (レグ 2〜3 本分) で充電の入れ方が効く. 充電器 1 台.

    全レグで「降地から充電器へ戻る余力」を残せる容量にしてあり (座礁の罠では
    なく), 充電の回数・タイミング・充電器 1 台の順番待ちが makespan を左右する。
    """
    coords = {"D": (0, 0), "IN": (30, 0), "OUT": (30, 60), "CH": (15, 30)}
    for i in range(4):
        coords[f"M{i + 1}"] = (60, 20 * i)
    works = [
        WorkType(f"w{i}", ((f"M{i % 4 + 1}", 40),), route_start="IN", route_end="OUT")
        for i in range(8)
    ]
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=2, capacity=1, handling_time=10,
        enable_battery=True, charger="CH", charger_count=1,
        battery_capacity=200, charge_time=100,
    )


def asymmetric_travel() -> RoutingScenario:
    """一方通行の環状レーン. 順方向 1 区間 15s, 逆走は環を回る (最大 105s)."""
    ring = ["D", "IN", "M1", "M2", "M3", "M4", "OUT", "R"]  # R: 帰還専用区間
    n = len(ring)
    travel: dict[tuple[str, str], int] = {}
    for i, a in enumerate(ring):
        for j, b in enumerate(ring):
            if a != b:
                travel[(a, b)] = 15 * ((j - i) % n)
    works = [
        WorkType(f"w{i}", ((f"M{i % 2 + 1}", 40), (f"M{i % 2 + 3}", 40)), route_start="IN", route_end="OUT")
        for i in range(6)
    ]
    return RoutingScenario(
        ring, travel, "D", works,
        amr_count=2, capacity=1, handling_time=10,
    )


def balanced_easy() -> RoutingScenario:
    """際立ったボトルネックのない基準ケース."""
    coords = {"D": (0, 0), "IN": (10, 0), "OUT": (10, 30)}
    for i in range(4):
        coords[f"M{i + 1}"] = (35 + 15 * (i % 2), 10 + 15 * (i // 2))
    works = [
        WorkType(f"w{i}", ((f"M{i % 4 + 1}", 60), (f"M{(i + 2) % 4 + 1}", 60)), route_start="IN", route_end="OUT")
        for i in range(5)
    ]
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=3, capacity=1, handling_time=10,
    )


def adversarial_ect() -> RoutingScenario:
    """ECT (早い dropoff 優先) への罠を 3 組並べた設計.

    各組 k: 近い積地 P1k の短レグワーク Sk (加工 400s) と, 遠い積地 P2k の
    ワーク Lk (加工 30s + 長い後工程) が同じ機械 Mk を取り合う。ECT は
    「早く降ろせる」Sk を先に入れて Mk を 400s 塞ぎ, Lk の長い後工程の着手が
    遅れる。正解は Lk を先に通すこと。
    """
    coords: dict[str, tuple[float, float]] = {"D": (0, 0), "OUT": (0, 60)}
    works: list[WorkType] = []
    for k in range(3):
        x = 80 * k
        coords[f"P1{k}"] = (x + 5, 5)      # 近い積地 (罠)
        coords[f"P2{k}"] = (x + 45, 5)     # 遠い積地 (正解はこちらが先)
        coords[f"M{k}"] = (x + 25, 30)
        coords[f"M2{k}"] = (x + 25, 50)
        coords[f"M3{k}"] = (x + 25, 70)
        works.append(WorkType(f"S{k}", ((f"M{k}", 400),), route_start=f"P1{k}", route_end="OUT"))
        works.append(
            WorkType(
                f"L{k}", ((f"M{k}", 30), (f"M2{k}", 150), (f"M3{k}", 150)),
                route_start=f"P2{k}", route_end="OUT",
            )
        )
    return RoutingScenario(
        list(coords), _coords_travel(coords), "D", works,
        amr_count=3, capacity=1, handling_time=10,
    )


SCENARIOS: dict[str, Callable[[], RoutingScenario]] = {
    "amr_bottleneck": amr_bottleneck,
    "machine_bottleneck": machine_bottleneck,
    "long_deadhead": long_deadhead,
    "many_short_jobs": many_short_jobs,
    "few_long_jobs": few_long_jobs,
    "hand_sensitive": hand_sensitive,
    "battery_sensitive": battery_sensitive,
    "asymmetric_travel": asymmetric_travel,
    "balanced_easy": balanced_easy,
    "adversarial_ect": adversarial_ect,
}
