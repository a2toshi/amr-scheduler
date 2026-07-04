"""ガントチャート HTML 出力(依存: 標準ライブラリのみ).

solver 結果を SVG ガントチャートに描画する。AMR レーンは搬送レグを,
機械レーンは加工バーと blocking 占有帯を表示する。ホバーで詳細を出す。
"""
from __future__ import annotations

import html
from typing import Optional

from .scenario import RoutingResult, RoutingScenario


# -------------------------------------------------- #
# 定数(見た目)
# -------------------------------------------------- #
_PX_PER_SEC = 0.08  # 横方向スケール
_LANE_H = 32  # レーン高さ [px]
_BAR_H = 20  # バー高さ [px]
_LEFT_PAD = 120  # レーン名の左余白
_TOP_PAD = 40  # 上余白(時間軸)
_RIGHT_PAD = 40
_BOTTOM_PAD = 40

# ワーク種別ごとのベース色(HSL)。ワーク個体は明度で差別化する
_HUES = [210, 20, 140, 280, 50, 320, 180]  # blue, orange, green, purple, yellow, magenta, cyan


# -------------------------------------------------- #
# 公開 API
# -------------------------------------------------- #
def write_gantt_html(scn: RoutingScenario, result: RoutingResult, path: str) -> None:
    """ガント HTML をファイルに出力."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(generate_gantt_html(scn, result))


def generate_gantt_html(scn: RoutingScenario, result: RoutingResult) -> str:
    """ガント HTML を文字列で返す."""
    if result.makespan is None:
        return _empty_html("解が存在しないためガントチャートを描画できません。")

    lanes = _build_lanes(scn, result)
    color_map = _assign_colors(scn)

    ms = result.makespan
    plot_w = int(ms * _PX_PER_SEC) + 20
    plot_h = _LANE_H * len(lanes)
    svg_w = _LEFT_PAD + plot_w + _RIGHT_PAD
    svg_h = _TOP_PAD + plot_h + _BOTTOM_PAD

    svg = _render_svg(scn, result, lanes, color_map, plot_w, plot_h, svg_w, svg_h)
    return _wrap_html(scn, result, svg, color_map)


# -------------------------------------------------- #
# レーン構築
# -------------------------------------------------- #
def _build_lanes(scn: RoutingScenario, result: RoutingResult) -> list[dict]:
    """レーン一覧を返す. 上から AMR → 機械 spot の順."""
    lanes: list[dict] = []

    # --- AMR レーン ---
    by_amr: dict[int, list[dict]] = {}
    for lg in result.legs:
        by_amr.setdefault(lg["amr"], []).append(lg)
    for a in range(scn.amr_count):
        legs = sorted(by_amr.get(a, []), key=lambda x: x["pickup"])
        bars: list[dict] = []
        soc_pts: list[tuple[int, int]] = []  # (time, soc) の折れ線点列
        busy = 0  # 占有時間の総和 (稼働率の分子)
        for lg in legs:
            busy += lg["dropoff"] - lg["pickup"]
            tip = (
                f"leg{lg['leg']} w{lg['work']}s{lg['idx']} "
                f"{lg['from']}→{lg['to']}  "
                f"pick={lg['pickup']} drop={lg['dropoff']}"
            )
            if "hand" in lg:
                tip += f"  hand={lg['hand']}"
                if lg.get("changed_hand"):
                    tip += " *swap"
            if "soc_pick" in lg:
                tip += f"  soc={lg['soc_pick']}→{lg['soc_drop']}"
                if lg.get("charged_before"):
                    tip += " *chg"
                soc_pts.append((lg["pickup"], lg["soc_pick"]))
                soc_pts.append((lg["dropoff"], lg["soc_drop"]))
            bars.append(
                {
                    "kind": "leg",
                    "start": lg["pickup"],
                    "end": lg["dropoff"],
                    "work_id": lg["work"],
                    "tip": tip,
                    "label": f"w{lg['work']}s{lg['idx']}",
                    "swap": bool(lg.get("changed_hand")),  # ハンド交換を伴うレグ
                }
            )
        lanes.append(
            {"name": f"AMR{a}", "kind": "amr", "bars": bars, "soc_pts": soc_pts, "busy": busy}
        )

    # --- 機械レーン: 加工バー + blocking 帯 ---
    # (work, stage) -> 到着/出発レグの参照
    leg_by_wi: dict[tuple[int, int], dict] = {(lg["work"], lg["idx"]): lg for lg in result.legs}
    H = scn.handling_time
    # spot -> [(start, end, tip, kind)]
    proc_by_spot: dict[str, list[dict]] = {}
    block_by_spot: dict[str, list[dict]] = {}
    for p in result.processes:
        w, t, spot = p["work"], p["stage"], p["spot"]
        proc_by_spot.setdefault(spot, []).append(
            {
                "kind": "proc",
                "start": p["start"],
                "end": p["end"],
                "work_id": w,
                "tip": (
                    f"w{w}s{t} @ {spot}  proc[{p['start']}, {p['end']}]  "
                    f"dur={p['end'] - p['start']}"
                ),
                "label": f"w{w}s{t}",
            }
        )
        arr = leg_by_wi.get((w, t))
        dep = leg_by_wi.get((w, t + 1))
        if arr is not None and dep is not None:
            block_by_spot.setdefault(spot, []).append(
                {
                    "kind": "block",
                    "start": arr["dropoff"] - H,
                    "end": dep["pickup"] + H,
                    "work_id": w,
                    "tip": (
                        f"w{w}s{t} blocking @ {spot}  "
                        f"[{arr['dropoff'] - H}, {dep['pickup'] + H}]"
                    ),
                }
            )

    # 機械 spot は works の工程で登場した順を維持(depot と未使用 spot は除外)
    seen: dict[str, None] = {}
    for work in scn.works:
        for spot, _ in work.stages:
            seen.setdefault(spot, None)
    for spot in seen:
        lanes.append(
            {
                "name": spot,
                "kind": "machine",
                "bars": sorted(proc_by_spot.get(spot, []), key=lambda x: x["start"]),
                "blocks": sorted(block_by_spot.get(spot, []), key=lambda x: x["start"]),
            }
        )
    return lanes


# -------------------------------------------------- #
# 色割り当て
# -------------------------------------------------- #
def _assign_colors(scn: RoutingScenario) -> dict[int, tuple[str, str]]:
    """work_id -> (fill, stroke). ワーク種別で色相, 個体で明度を微調整."""
    # 種別ごとに hue を割り当てる
    type_hue: dict[str, int] = {}
    for w in scn.works:
        if w.name not in type_hue:
            type_hue[w.name] = _HUES[len(type_hue) % len(_HUES)]
    # 種別内のインデックスを付ける(明度に反映)
    idx_in_type: dict[int, int] = {}
    counter: dict[str, int] = {}
    for wid, w in enumerate(scn.works):
        idx_in_type[wid] = counter.get(w.name, 0)
        counter[w.name] = counter.get(w.name, 0) + 1

    out: dict[int, tuple[str, str]] = {}
    for wid, w in enumerate(scn.works):
        hue = type_hue[w.name]
        n = max(1, counter[w.name])
        # 明度: 50% を中心に ±15% で分散
        light = 45 + int(30 * (idx_in_type[wid] / max(1, n - 1))) if n > 1 else 55
        fill = f"hsl({hue},70%,{light}%)"
        stroke = f"hsl({hue},70%,{max(20, light - 25)}%)"
        out[wid] = (fill, stroke)
    return out


# -------------------------------------------------- #
# SVG 描画
# -------------------------------------------------- #
def _render_svg(
    scn: RoutingScenario,
    result: RoutingResult,
    lanes: list[dict],
    color_map: dict[int, tuple[str, str]],
    plot_w: int,
    plot_h: int,
    svg_w: int,
    svg_h: int,
) -> str:
    ms = result.makespan or 0
    battery = scn.enable_battery
    soc_cap = max(1, scn.battery_capacity)  # SoC 折れ線の縦スケール (0除算回避)

    parts: list[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w}" height="{svg_h}" '
        f'font-family="ui-monospace,Menlo,Consolas,monospace" font-size="11">'
    )

    # 背景
    parts.append(f'<rect x="0" y="0" width="{svg_w}" height="{svg_h}" fill="#fafafa"/>')

    # --- 時間軸(上部) ---
    tick = _nice_tick(ms)
    parts.append(f'<g stroke="#bbb" stroke-width="0.5">')
    t = 0
    while t <= ms:
        x = _LEFT_PAD + int(t * _PX_PER_SEC)
        parts.append(f'<line x1="{x}" y1="{_TOP_PAD}" x2="{x}" y2="{_TOP_PAD + plot_h}"/>')
        t += tick
    parts.append('</g>')

    parts.append('<g fill="#333" text-anchor="middle">')
    t = 0
    while t <= ms:
        x = _LEFT_PAD + int(t * _PX_PER_SEC)
        parts.append(f'<text x="{x}" y="{_TOP_PAD - 8}">{t}</text>')
        t += tick
    parts.append('</g>')

    # --- レーン ---
    for i, lane in enumerate(lanes):
        y = _TOP_PAD + i * _LANE_H
        # レーン境界(薄い横線)
        parts.append(
            f'<line x1="{_LEFT_PAD}" y1="{y + _LANE_H}" '
            f'x2="{_LEFT_PAD + plot_w}" y2="{y + _LANE_H}" '
            f'stroke="#e0e0e0"/>'
        )
        # レーン名
        parts.append(
            f'<text x="{_LEFT_PAD - 10}" y="{y + _LANE_H / 2 + 4}" '
            f'text-anchor="end" fill="#333">{html.escape(lane["name"])}</text>'
        )

        # blocking 帯(先に描画して背景に置く)
        for bl in lane.get("blocks", []):
            fill, _ = color_map.get(bl["work_id"], ("#ccc", "#999"))
            bx, bw = _bar_xy(bl["start"], bl["end"])
            parts.append(
                f'<rect x="{bx}" y="{y + 2}" width="{bw}" height="{_LANE_H - 4}" '
                f'fill="{fill}" fill-opacity="0.15" stroke="none">'
                f'<title>{html.escape(bl["tip"])}</title></rect>'
            )

        # メインバー
        for b in lane.get("bars", []):
            fill, stroke = color_map.get(b["work_id"], ("#ccc", "#999"))
            bx, bw = _bar_xy(b["start"], b["end"])
            by = y + (_LANE_H - _BAR_H) // 2
            parts.append(
                f'<rect x="{bx}" y="{by}" width="{bw}" height="{_BAR_H}" '
                f'fill="{fill}" stroke="{stroke}" stroke-width="1" rx="2">'
                f'<title>{html.escape(b["tip"])}</title></rect>'
            )
            # バーが十分広ければラベルを載せる
            if bw >= 34 and b.get("label"):
                parts.append(
                    f'<text x="{bx + bw / 2}" y="{by + _BAR_H / 2 + 4}" '
                    f'text-anchor="middle" fill="white" pointer-events="none">'
                    f'{html.escape(b["label"])}</text>'
                )
            # ハンド交換マーカー: 交換を伴うレグの左端に縦ストライプ + ▼
            if b.get("swap"):
                parts.append(
                    f'<rect x="{bx}" y="{by}" width="3" height="{_BAR_H}" '
                    f'fill="#c026d3"><title>hand swap before this leg</title></rect>'
                )
                parts.append(
                    f'<polygon points="{bx - 3},{by - 7} {bx + 5},{by - 7} {bx + 1},{by - 1}" '
                    f'fill="#c026d3"><title>hand swap before this leg</title></polygon>'
                )

        # SoC 折れ線オーバーレイ (バッテリー有効時のみ, レーン内を縦に正規化)
        if battery and lane.get("soc_pts"):
            y_top, y_bot = y + 3, y + _LANE_H - 3
            pts = " ".join(
                f"{_LEFT_PAD + int(t * _PX_PER_SEC)},"
                f"{y_bot - (v / soc_cap) * (y_bot - y_top):.1f}"
                for t, v in lane["soc_pts"]
            )
            parts.append(
                f'<polyline points="{pts}" fill="none" stroke="#0891b2" '
                f'stroke-width="1.2" stroke-opacity="0.85" pointer-events="none"/>'
            )

    # makespan 縦線
    x_ms = _LEFT_PAD + int(ms * _PX_PER_SEC)
    parts.append(
        f'<line x1="{x_ms}" y1="{_TOP_PAD}" x2="{x_ms}" y2="{_TOP_PAD + plot_h}" '
        f'stroke="#d33" stroke-width="1.5" stroke-dasharray="4 3"/>'
    )
    parts.append(
        f'<text x="{x_ms + 4}" y="{_TOP_PAD - 8}" fill="#d33">makespan={ms}</text>'
    )

    parts.append('</svg>')
    return "".join(parts)


def _bar_xy(start: int, end: int) -> tuple[int, int]:
    x = _LEFT_PAD + int(start * _PX_PER_SEC)
    w = max(1, int((end - start) * _PX_PER_SEC))
    return x, w


def _nice_tick(ms: int) -> int:
    """時間軸グリッド間隔. 目盛が 8〜15 本くらいになる値を選ぶ."""
    candidates = [30, 60, 120, 300, 600, 900, 1800, 3600]
    for c in candidates:
        if ms / c <= 15:
            return c
    return 3600


# -------------------------------------------------- #
# HTML ラッパ
# -------------------------------------------------- #
def _wrap_html(
    scn: RoutingScenario,
    result: RoutingResult,
    svg: str,
    color_map: dict[int, tuple[str, str]],
) -> str:
    lb = result.lower_bounds
    bound = f"{result.best_bound:.1f}" if result.best_bound is not None else "-"
    gap = f"{(result.gap or 0.0) * 100:.2f}%" if result.gap is not None else "-"

    # 凡例: work_type ごとに代表色を出す
    seen_type: dict[str, int] = {}
    for wid, w in enumerate(scn.works):
        seen_type.setdefault(w.name, wid)
    legend_items = "".join(
        f'<span class="lg-item"><span class="sw" style="background:{color_map[wid][0]};'
        f'border-color:{color_map[wid][1]}"></span>{html.escape(name)}</span>'
        for name, wid in seen_type.items()
    )

    n_legs = sum(len(w.stages) + 1 for w in scn.works)
    ms = result.makespan or 0
    ms_txt = str(result.makespan) if result.makespan is not None else "-"

    # --- AMR 稼働率 (占有時間 / makespan) ---
    busy: dict[int, int] = {}
    for lg in result.legs:
        busy[lg["amr"]] = busy.get(lg["amr"], 0) + (lg["dropoff"] - lg["pickup"])
    util_items = "".join(
        f'<div>AMR{a}: <b>{(busy.get(a, 0) / ms * 100 if ms else 0):.0f}%</b> '
        f'({busy.get(a, 0)}s)</div>'
        for a in range(scn.amr_count)
    )

    # --- 下界内訳 (ネックの可視化) ---
    lb_items = "".join(
        f"<div>{k}: {lb[k]}</div>"
        for k in ("machine_load", "job_path", "amr_busy", "battery_amr")
        if k in lb
    )

    # --- マーカー凡例 (該当機能があるときだけ) ---
    n_swaps = sum(1 for lg in result.legs if lg.get("changed_hand"))
    marker_notes = ""
    if scn.enable_hand_change:
        marker_notes += (
            f'<span class="lg-item"><span class="sw" '
            f'style="background:#c026d3;border-color:#7e1a8f"></span>'
            f'ハンド交換 (計 {n_swaps} 回)</span>'
        )
    if scn.enable_battery:
        marker_notes += (
            '<span class="lg-item"><span class="socline"></span>'
            'SoC 折れ線 (レーン内 0〜C)</span>'
        )

    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<title>AMR routing gantt</title>
<style>
  body {{ font-family: ui-monospace, Menlo, Consolas, monospace; margin: 20px; color:#222; }}
  h1 {{ font-size: 15px; margin: 0 0 8px; }}
  h2 {{ font-size: 12px; margin: 10px 0 4px; color:#555; font-weight:600; }}
  .meta {{ display: flex; gap: 18px; flex-wrap: wrap; font-size: 12px; margin-bottom: 4px; }}
  .meta div {{ background:#f0f0f0; padding:4px 8px; border-radius:4px; }}
  .stats {{ display: flex; gap: 12px; flex-wrap: wrap; font-size: 12px; margin-bottom: 4px; }}
  .stats div {{ background:#eef3f7; padding:4px 8px; border-radius:4px; }}
  .legend {{ margin: 8px 0 12px; font-size: 12px; }}
  .lg-item {{ display:inline-flex; align-items:center; margin-right:14px; }}
  .sw {{ display:inline-block; width:14px; height:14px; margin-right:6px; border:1px solid; border-radius:2px; }}
  .socline {{ display:inline-block; width:16px; height:0; margin-right:6px;
             border-top:2px solid #0891b2; }}
  .chart {{ overflow-x: auto; background:white; border:1px solid #ddd; }}
</style></head>
<body>
<h1>AMR routing gantt</h1>
<div class="meta">
  <div>status: {html.escape(result.status)}</div>
  <div>makespan: {ms_txt}</div>
  <div>bound: {bound}</div>
  <div>gap: {gap}</div>
  <div>runtime: {result.runtime_s:.2f}s</div>
  <div>works: {len(scn.works)} (legs: {n_legs})</div>
  <div>amr: {scn.amr_count}</div>
  <div>H: {scn.handling_time}s</div>
</div>
<h2>AMR 稼働率</h2>
<div class="stats">{util_items}</div>
<h2>下界内訳 (combined={lb.get('combined', '-')})</h2>
<div class="stats">{lb_items}</div>
<div class="legend">{legend_items}{marker_notes}</div>
<div class="chart">{svg}</div>
</body></html>
"""


def _empty_html(msg: str) -> str:
    return (
        "<!doctype html><meta charset='utf-8'>"
        f"<body style='font-family:sans-serif;padding:20px'>{html.escape(msg)}</body>"
    )
