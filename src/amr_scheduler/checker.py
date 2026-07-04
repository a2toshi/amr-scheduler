"""独立チェッカ(SPEC §8).

solver には依存しない(scenario のデータ型のみ import). solver の内部変数を
覗けない構図にして, 「解だけ見て検算する第三者」としての独立性を構造で担保する。
"""
from typing import Optional

from .scenario import RoutingResult, RoutingScenario


def check_routing(scn: RoutingScenario, result: RoutingResult) -> list[str]:
    """solver から独立に解を再検査し, 違反のリスト(空なら整合)を返す.

    solver の内部変数には触れず, result の dict と scn だけから再計算する
    (= モデルを知らない第三者が解だけ見て検算する構図)。

    対応項目(§8): 1.レグ占有, 2.加工&precedence, 3.機械blocking,
    4.AMR(担当・空走・始発), 5.makespan, 6.バッテリー (enable_battery=True のみ),
    7.ハンドチェンジ (enable_hand_change=True のみ)。
    """
    errs: list[str] = []
    if result.makespan is None:
        return errs  # 解なしは検査対象外

    H = scn.handling_time

    # (work, idx) -> leg dict. 到着/出発レグの相互参照に使う
    leg_by_wi: dict[tuple[int, int], dict] = {(lg["work"], lg["idx"]): lg for lg in result.legs}

    # --- 1. レグ占有: dropoff - pickup == τ(from,to) + 2H ---
    for lg in result.legs:
        drive = scn.time(lg["from"], lg["to"])  # 独立に再計算
        expect = drive + 2 * H
        actual = lg["dropoff"] - lg["pickup"]
        if actual != expect:
            errs.append(f"leg{lg['leg']}: 占有 {actual} != λ+2H {expect} (λ={drive}, H={H})")
        if lg["pickup"] < 0:
            errs.append(f"leg{lg['leg']}: pickup<0 ({lg['pickup']})")

    # --- 2. 加工: 時間 / spot整合 / precedence ---
    for p in result.processes:
        w, t, spot = p["work"], p["stage"], p["spot"]
        def_spot, ptime = scn.works[w].stages[t]

        if p["end"] - p["start"] != ptime:
            errs.append(f"work{w} stage{t}: 加工 {p['end'] - p['start']} != ptime {ptime}")
        if spot != def_spot:
            errs.append(f"work{w} stage{t}: spot {spot} != stages定義 {def_spot}")

        arr = leg_by_wi.get((w, t))  # 搬入レグ
        dep = leg_by_wi.get((w, t + 1))  # 搬出レグ
        if arr is None or dep is None:
            errs.append(f"work{w} stage{t}: 到着/出発レグが欠落")
            continue
        # 搬入レグの降地・搬出レグの積地が機械spotと一致するはず
        if arr["to"] != spot:
            errs.append(f"work{w} stage{t}: 搬入レグの降地 {arr['to']} != {spot}")
        if dep["from"] != spot:
            errs.append(f"work{w} stage{t}: 搬出レグの積地 {dep['from']} != {spot}")
        # precedence: 着いてから加工開始, 加工後に搬出
        if p["start"] < arr["dropoff"]:
            errs.append(f"work{w} stage{t}: 加工開始 {p['start']} < 搬入dropoff {arr['dropoff']}")
        if dep["pickup"] < p["end"]:
            errs.append(f"work{w} stage{t}: 搬出pickup {dep['pickup']} < 加工終了 {p['end']}")

    # --- 3. 機械blocking: 同一spotの占有 [dropoff_arr - H, pickup_dep + H) 非重複 ---
    occ_by_spot: dict[str, list[tuple[int, int, str]]] = {}
    for p in result.processes:
        w, t, spot = p["work"], p["stage"], p["spot"]
        arr = leg_by_wi.get((w, t))
        dep = leg_by_wi.get((w, t + 1))
        if arr is None or dep is None:
            continue
        occ_by_spot.setdefault(spot, []).append((arr["dropoff"] - H, dep["pickup"] + H, f"work{w}stage{t}"))
    for spot, ivs in occ_by_spot.items():
        ivs.sort()  # 開始時刻で整列
        max_end: Optional[int] = None
        max_name = ""
        for s, e, n in ivs:
            if max_end is not None and s < max_end:
                errs.append(f"spot {spot}: 占有重複 {max_name}(..{max_end}) と {n}({s}..)")
            if max_end is None or e > max_end:
                max_end, max_name = e, n

    # --- 4. AMR: 担当範囲 / 同一AMRの遷移(空走+非重複) / 始発のdepot移動 ---
    #   solver の arc 変数は見ず, 各 AMR のレグを pickup 時刻順に並べて
    #   処理順を復元し(capacity=1 なので時刻順=処理順), 遷移を検算する。
    charger = scn.charger
    ct = scn.charge_time if scn.enable_battery else 0
    by_amr: dict[int, list[dict]] = {}
    for lg in result.legs:
        a = lg.get("amr")
        if a is None:
            errs.append(f"leg{lg['leg']}: amr 未割当")
            continue
        if not (0 <= a < scn.amr_count):
            errs.append(f"leg{lg['leg']}: amr {a} が範囲外 [0,{scn.amr_count})")
            continue
        by_amr.setdefault(a, []).append(lg)
    for a, lgs in by_amr.items():
        lgs.sort(key=lambda x: x["pickup"])  # 時刻順 = AMR の処理順
        # 始発: 最初のレグは depot から積地へ移動する余裕が要る
        first = lgs[0]
        need0 = scn.time(scn.depot, first["from"])
        if first["pickup"] < need0:
            errs.append(
                f"AMR{a}: 始発 leg{first['leg']} pickup {first['pickup']} "
                f"< τ(depot,{first['from']}) {need0}"
            )
        # 連続レグ間: 前レグ降地 -> 次レグ積地 の空走 + 時間非重複
        # 充電あり (charged_before=True) のときは充電器経由の遅延を要求する
        for prev, cur in zip(lgs, lgs[1:]):
            if cur.get("charged_before") and charger is not None:
                need = (
                    prev["dropoff"] + scn.time(prev["to"], charger)
                    + ct + scn.time(charger, cur["from"])
                )
            else:
                need = prev["dropoff"] + scn.time(prev["to"], cur["from"])
            if cur["pickup"] < need:
                errs.append(
                    f"AMR{a}: leg{prev['leg']}->leg{cur['leg']} pickup "
                    f"{cur['pickup']} < 必要時刻 {need}"
                )

    # --- 6. バッテリー: SoC 独立シミュレート + 充電器容量 + 到達可否 ---
    if scn.enable_battery:
        C = scn.battery_capacity
        if scn.charger is None:
            errs.append("enable_battery=True だが charger 未設定")
        else:
            charger_spot = scn.charger
            # 6a. 各レグの SoC を独立に再計算し, 報告値と一致するかを検証
            for lg in result.legs:
                soc_p = lg.get("soc_pick")
                soc_d = lg.get("soc_drop")
                if soc_p is None or soc_d is None:
                    errs.append(f"leg{lg['leg']}: enable_battery だが SoC 欠落")
                    continue
                # 消費: soc_drop = soc_pick - τ(from, to) (積載走行のみ)
                lam = scn.time(lg["from"], lg["to"])
                if soc_d != soc_p - lam:
                    errs.append(
                        f"leg{lg['leg']}: soc_drop {soc_d} != soc_pick - λ "
                        f"({soc_p} - {lam} = {soc_p - lam})"
                    )
                if soc_p < 0 or soc_p > C:
                    errs.append(f"leg{lg['leg']}: soc_pick {soc_p} が [0,{C}] 外")
                if soc_d < 0 or soc_d > C:
                    errs.append(f"leg{lg['leg']}: soc_drop {soc_d} が [0,{C}] 外")

            # 6b. 満充電回復: charged_before なら soc_pick == C - τ(charger, from)
            for lg in result.legs:
                if not lg.get("charged_before"):
                    continue
                soc_p = lg.get("soc_pick")
                reach = scn.time(charger_spot, lg["from"])
                if soc_p is not None and soc_p != C - reach:
                    errs.append(
                        f"leg{lg['leg']}: 充電後 soc_pick {soc_p} != C - τ(charger,{lg['from']}) "
                        f"({C} - {reach} = {C - reach})"
                    )

            # 6c. AMR 遷移で "充電器到達可否" 検算 (前レグの soc_drop >= τ(prev.to, charger))
            for a, lgs in by_amr.items():
                lgs_sorted = sorted(lgs, key=lambda x: x["pickup"])
                for prev, cur in zip(lgs_sorted, lgs_sorted[1:]):
                    if not cur.get("charged_before"):
                        # 充電なし: SoC 連続性 (前レグ soc_drop - 空走 == cur soc_pick)
                        deadhead = scn.time(prev["to"], cur["from"])
                        p_drop = prev.get("soc_drop")
                        c_pick = cur.get("soc_pick")
                        if p_drop is not None and c_pick is not None:
                            if c_pick != p_drop - deadhead:
                                errs.append(
                                    f"AMR{a}: leg{prev['leg']}->leg{cur['leg']} SoC 連続性違反 "
                                    f"cur.soc_pick {c_pick} != prev.soc_drop - deadhead "
                                    f"({p_drop} - {deadhead} = {p_drop - deadhead})"
                                )
                    else:
                        # 充電あり: 前レグ降地から充電器までの燃料が足りるか
                        to_ch = scn.time(prev["to"], charger_spot)
                        p_drop = prev.get("soc_drop")
                        if p_drop is not None and p_drop < to_ch:
                            errs.append(
                                f"AMR{a}: leg{prev['leg']}->leg{cur['leg']} 充電器到達不可 "
                                f"prev.soc_drop {p_drop} < τ(prev.to,charger) {to_ch}"
                            )

            # 6d. 始発レグ: 満充電で depot 出発, つまり soc_pick == C - τ(depot, from)
            for a, lgs in by_amr.items():
                first = sorted(lgs, key=lambda x: x["pickup"])[0]
                if first.get("charged_before"):
                    errs.append(f"AMR{a}: 始発 leg{first['leg']} で charged_before=True (不許可)")
                soc_p = first.get("soc_pick")
                need = C - scn.time(scn.depot, first["from"])
                if soc_p is not None and soc_p != need:
                    errs.append(
                        f"AMR{a}: 始発 leg{first['leg']} soc_pick {soc_p} != C - τ(depot,{first['from']}) {need}"
                    )

            # 6e. 充電器容量: 充電インターバル [charge_arrival, +ct] が同時に k 本以下
            charge_ivs: list[tuple[int, int, int]] = []
            for lg in result.legs:
                if not lg.get("charged_before"):
                    continue
                s = lg.get("charge_arrival")
                if s is None:
                    errs.append(f"leg{lg['leg']}: charged_before だが charge_arrival 欠落")
                    continue
                charge_ivs.append((s, s + scn.charge_time, lg["leg"]))
            # capacity=k での cumulative 検算: 各時点の同時本数
            events: list[tuple[int, int, int]] = []  # (time, delta, leg)
            for s, e, lid in charge_ivs:
                events.append((s, +1, lid))
                events.append((e, -1, lid))
            events.sort()
            active = 0
            for _, delta, _ in events:
                active += delta
                if active > scn.charger_count:
                    errs.append(
                        f"充電器容量超過: 同時充電 {active} > k={scn.charger_count} "
                        f"(該当区間の情報は charge_arrival でトレース)"
                    )
                    break

    # --- 7. ハンドチェンジ: AMR ごとのハンド遷移を独立に再構成して検証 ---
    #   solver/heuristic の内部状態は見ず, 各 AMR のレグを pickup 順に並べ,
    #   連続レグのハンドが変わる境界で station 寄り道の時間が確保されているか,
    #   一致時は寄り道ゼロか, 初回装着が無料か, 報告フラグが正しいかを検算する。
    if scn.enable_hand_change:
        station = scn.hand_station
        hct = scn.hand_change_time
        if station is None:
            errs.append("enable_hand_change=True だが hand_station 未設定")
        else:
            for a, lgs in by_amr.items():
                lgs_sorted = sorted(lgs, key=lambda x: x["pickup"])
                # 始発レグ: 初回装着は無料 (寄り道なし) のはず
                first = lgs_sorted[0]
                if first.get("changed_hand"):
                    errs.append(
                        f"AMR{a}: 始発 leg{first['leg']} で changed_hand=True "
                        "(初回装着は無料のはず)"
                    )
                for prev, cur in zip(lgs_sorted, lgs_sorted[1:]):
                    prev_hand = scn.works[prev["work"]].hand
                    cur_hand = scn.works[cur["work"]].hand
                    need_change = cur_hand != prev_hand
                    reported = bool(cur.get("changed_hand"))
                    if need_change != reported:
                        errs.append(
                            f"AMR{a}: leg{prev['leg']}->leg{cur['leg']} changed_hand "
                            f"{reported} != 期待 {need_change} (hand {prev_hand}->{cur_hand})"
                        )
                    if need_change:
                        need = (
                            prev["dropoff"] + scn.time(prev["to"], station)
                            + hct + scn.time(station, cur["from"])
                        )
                        if cur["pickup"] < need:
                            errs.append(
                                f"AMR{a}: leg{prev['leg']}->leg{cur['leg']} ハンド交換の "
                                f"寄り道不足 pickup {cur['pickup']} < 必要時刻 {need} "
                                f"(drop->station->pick + 交換{hct})"
                            )

    # --- 5. makespan = 全ワーク帰着レグ dropoff の最大 ---
    returns: list[int] = []
    for w, work in enumerate(scn.works):
        last_idx = len(work.stages)  # 帰着レグの idx (= S)
        lg = leg_by_wi.get((w, last_idx))
        if lg is None:
            errs.append(f"work{w}: 帰着レグ(idx={last_idx})が欠落")
        else:
            returns.append(lg["dropoff"])
    if returns and result.makespan != max(returns):
        errs.append(f"makespan {result.makespan} != 全帰着の最大 {max(returns)}")

    return errs
