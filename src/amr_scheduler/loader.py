"""YAML/JSON 入力 → RoutingScenario (INPUT_SCHEMA.md の契約を実装).

自然言語 → LLM → この YAML → ソルバ の中間層。ユーザーや LLM が書きやすいよう
入力糖衣を吸収して素の ``RoutingScenario`` dataclass を組み立てる:

- ``travel_mode``: ``matrix`` (対称なら片方向だけ書けば逆方向を補完) /
  ``coords`` (座標 + ``speed`` から全ペアの移動時間を生成)。
- ``works[].count``: 個体数を指定すると count 個へ展開 (dataclass は個体ごと 1 要素)。
- ``battery`` / ``hand_change``: 任意ブロック。省略すると無効。

``checker.py`` / ``heuristic.py`` と同じ独立性方針: ``scenario`` と ``yaml`` のみに
依存し, ``solver`` / ``ortools`` を import しない。

検証はしない (純粋なビルダ)。呼び出し側で ``scn.validate()`` を回すこと
(``validate()`` の違反メッセージは LLM への修復フィードバックにそのまま使える)。
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import yaml

from .scenario import RoutingScenario, WorkType


def load_scenario(path: str | Path) -> RoutingScenario:
    """YAML または JSON ファイルを読み ``RoutingScenario`` を返す (未検証).

    拡張子 ``.json`` は JSON、それ以外は YAML として解釈する
    (YAML は JSON の上位互換なので実質どちらでも読める)。
    """
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError(f"シナリオファイルのトップは辞書であること (実際: {type(data).__name__})")
    return scenario_from_dict(data)


def scenario_from_dict(d: dict[str, Any]) -> RoutingScenario:
    """パース済み dict から ``RoutingScenario`` を組み立てる (未検証)."""
    spots: list[str] = list(d["spots"])
    depot: str = d["depot"]

    travel = _build_travel(d, spots)
    works = _build_works(d["works"])

    amr = d.get("amr", {})
    battery = d.get("battery") or {}
    hand = d.get("hand_change") or {}

    batt_on = bool(battery.get("enable", False))
    hand_on = bool(hand.get("enable", False))

    return RoutingScenario(
        spots=spots,
        travel=travel,
        depot=depot,
        works=works,
        amr_count=int(amr.get("count", d.get("amr_count", 1))),
        capacity=int(amr.get("capacity", d.get("capacity", 1))),
        handling_time=int(d.get("handling_time", 180)),
        # バッテリー (省略 = 無効)
        enable_battery=batt_on,
        charger=battery.get("charger") if batt_on else None,
        charger_count=int(battery.get("charger_count", 1)),
        battery_capacity=int(battery.get("capacity", 0)) if batt_on else 0,
        charge_time=int(battery.get("charge_time", 0)) if batt_on else 0,
        # ハンドチェンジ (省略 = 無効)
        enable_hand_change=hand_on,
        hand_station=hand.get("station") if hand_on else None,
        hand_change_time=int(hand.get("change_time", 0)) if hand_on else 0,
    )


# -------------------------------------------------- #
# 糖衣の展開
# -------------------------------------------------- #
def _build_works(work_dicts: list[dict[str, Any]]) -> list[WorkType]:
    """``works[]`` を count 展開して個体リストにする."""
    works: list[WorkType] = []
    for wd in work_dicts:
        wt = WorkType(
            name=wd["name"],
            stages=tuple((s[0], int(s[1])) for s in wd["stages"]),
            route_start=wd.get("route_start"),
            route_end=wd.get("route_end"),
            hand=wd.get("hand", "default"),
        )
        count = int(wd.get("count", 1))
        works.extend(wt for _ in range(count))
    return works


def _build_travel(d: dict[str, Any], spots: list[str]) -> dict[tuple[str, str], int]:
    """``travel_mode`` に応じて有向移動時間 dict を構築する.

    matrix: 明示された辺をそのまま採り, 逆方向が明示されていなければ対称補完する
            (非対称にしたい辺は両方向を明示すればよい)。
    coords: 全 spot ペアについてユークリッド距離 / speed を丸めて生成する。
    """
    mode = d.get("travel_mode", "matrix")

    if mode == "coords":
        coords = {k: (float(v[0]), float(v[1])) for k, v in d["coords"].items()}
        speed = float(d.get("speed", 1.0))
        travel: dict[tuple[str, str], int] = {}
        for a in spots:
            for b in spots:
                if a == b:
                    continue
                (ax, ay), (bx, by) = coords[a], coords[b]
                dist = math.hypot(ax - bx, ay - by)
                travel[(a, b)] = int(round(dist / speed))
        return travel

    if mode == "matrix":
        explicit: dict[tuple[str, str], int] = {}
        for row in d["travel"]:
            a, b, t = row[0], row[1], int(row[2])
            explicit[(a, b)] = t
        travel = dict(explicit)
        for (a, b), t in explicit.items():
            if (b, a) not in explicit:  # 逆方向未指定なら対称補完
                travel[(b, a)] = t
        return travel

    raise ValueError(f"未知の travel_mode: {mode!r} (matrix | coords)")
