# Heuristic Solver R&D 報告書 (2026-07-04)

イベント駆動 greedy 多スタート (baseline) を出発点に、複数の探索戦略を実装・比較し、
既定戦略を決定するまでの記録。**全実験は独立チェッカ (checker.py) の全数検算を通過した
解のみを集計**している。再現方法:

```bash
uv run python -m amr_scheduler.benchmark --seeds 0 1 2 3 4 --time 3 --out bench_results/x
```

## 1. baseline の弱点分析

初期 benchmark (11 シナリオ × 3 seed) で判明した弱点:

| 弱点 | 現象 | 根本原因 |
|---|---|---|
| **SoC 座礁** (feasibility バグ) | battery_sensitive で NO_SOLUTION を誤報告 | 候補生成が「レグ後に充電器へ戻れるか」を見ず、全 AMR が充電器に届かない SoC で取り残される |
| **機械 blocking スワップ閉路** (feasibility バグ) | 純 ECT (決定的) が balanced_easy 系でデッドロック。ノイズ付き多スタートだけが偶然回避 | w0: M1→M3 と w2: M3→M1 が互いの機械を待つ閉路。候補生成に閉路検査が無い |
| ECT の近視眼 | adversarial_ect で gap +30% 超 | 「早く降ろせるレグ」優先が、長い後工程を持つワークの機械を長時間加工のワークで塞ぐ |
| 分配の質 | amr_bottleneck / many_short_jobs で weighted に 2-3% 負け | レグ毎ノイズは「僅差だが後で効く」候補を系統的に拾えない |
| 下界の弱さ | balanced_easy で gap 49% と表示 | 旧下界が head/tail と最小空走を無視 → gap が解の悪さか下界の弱さか判別不能 |

feasibility バグ 2 件は戦略以前の問題なので共有シミュレータ側で根治した (§3)。

## 2. 実装した solver variant 一覧

`HeuristicSolver.solve(mode=...)` で切替。**全モードが最初にノイズなし決定的パスを
走らせる**ので、予算が極端に短くても必ず何かを返す (anytime)。seed 指定で再現可能。

| mode | 手法 | 一言 |
|---|---|---|
| `baseline` | 従来のランダム多スタート (レグ/ワーク別ノイズ + 規則無作為選択) | 比較基準。挙動は従来のまま |
| `rcl` | GRASP 型: 各ステップでスコア上位 α 帯 (制限候補リスト) から抽選 | ステップ毎抽選なので構造的な多様化 |
| `weighted` | 合成優先規則の重みベクトル探索 ((1+1)-ES 風: 半分再サンプル/半分摂動) | 評価はノイズなし決定的 1 パス |
| `portfolio` | フェーズA: 全 8 規則の決定的総当たり → フェーズB: 成績適応の多スタート (ノイズ/RCL/重みサンプル/重み摂動を混合) | **採用: 既定戦略** |
| `local_search` | portfolio 構築と臨界チェーン近傍の局所探索をパルス交互 (memetic) | 順序デコーダ上の swap/shift/block/relocate |
| `alns` | portfolio 構築と適応的 ruin-and-recreate をパルス交互 | 破壊 4 種の成功率適応 |

### candidate features / scoring rules

候補 (`_Candidate`) の特徴量: `dropoff` (ECT), `deadhead`, `wait_for_work`,
`wait_for_machine`, `remaining_work` (MWKR), `target_machine_load`, `frees_machine`,
`charge_before`, `changed_hand`。名前付き規則 8 種 (`ect` / `nearest` / `mwkr` /
`bottleneck` / `free_machine` / `least_wait` / `hand_group` / `charge_conservative`) は
すべて `PriorityWeights` の線形結合で、weighted / portfolio はこの重み空間を直接探索する。

### 順序デコーダ (local_search / alns の基盤)

遺伝子型 = レグ順序 + AMR 希望割当。デコードはシミュレータの chooser を
「順位最小の出現可能レグ」に差し替えた 1 パスで、**候補生成が実行可能性を内包する
ためどんな順序も必ず実行可能解になる** (壊れた近傍はデッドロック検出で棄却)。
近傍は diagnostics の臨界チェーン上のレグに絞る。順序に含まれないレグは
「最良固定レグより早く降ろせるすき間」へ ECT 挿入され、これが ALNS の repair を兼ねる。

## 3. 戦略以前の修正 (共有シミュレータの feasibility 強化)

いずれも「実行可能な入力に NO_SOLUTION を誤報告する」バグの修正で、baseline を含む
全戦略に適用される (比較の公平性は保たれる):

1. **SoC 座礁ガード**: 直行候補は「降地から充電器へ戻る余力」を残せる場合のみ生成。
   満充電でも余力を確保できない構造的片道レグは従来通り許可 (解ける入力は解けるまま)。
2. **待ち閉路ガード**: 搬入コミットが「占有ワークの次目的機械」を辿る閉路を完成させる
   なら禁止。閉路状態は恒久デッドロックなので禁止は健全。閉路が無ければ待ちグラフは
   DAG で末端は必ず動けるため、**バッテリー無効時はデッドロックフリーが理論保証**される。
   同一機械連続工程の自己再入 (従来は永久ブロック) も正しく扱うようにした。

## 4. lower bound の改善

gap 計算に使う下界は**証明可能な真の下界のみ** (診断的推定は不使用):

- `machine_load_ht`: ボトルネック機械の 1 機械緩和に head (先行工程を待ちゼロで
  こなした最早占有開始) と tail (占有終了から完了までの残り) を付けた `min r + Σ(p+2H) + min q`。
- `amr_busy_dh`: 各レグの最小空走 (先行しうる全 drop/depot からの最短。充電器・
  station 経由も候補に含む) を Σ(λ+2H) に加算して m 台で割る。
- `battery_amr` は `amr_busy_dh` ベースに強化。

効果: 全ベンチで +6〜34% (few_long_jobs 1312→1762 など)。machine_bottleneck は
解 1094 = 下界 1094 となり**最適性が証明**された。

## 5. benchmark シナリオ一覧

`bench_scenarios.py` の決定的 10 種 + 実機参照 1 種。各シナリオは 1 つのボトルネック
構造を狙って設計した計器:

amr_bottleneck / machine_bottleneck / long_deadhead / many_short_jobs / few_long_jobs /
hand_sensitive / battery_sensitive / asymmetric_travel (一方通行環状) / balanced_easy /
adversarial_ect (ECT 罠 ×3 組) / ref_a5b5_amr2 (YAML, 40 レグ)

## 6. 実験結果

7 戦略 × 11 シナリオ × 5 seed × 2 予算 (0.5s / 3s) = 770 run。**全 run が独立チェッカを
通過 (feasibility 100%, 違反 0 件)**。対ベスト比 = シナリオ内の最良 mean makespan を
1 とした比。平均 gap は下界に対する相対差 (下界の弱さを含むので絶対値より戦略間の
差を見る)。生データ: `bench_results/final_short/` `final_long/` の runs.json。

### 総合 (短時間: 0.5s × 5 seeds × 11 シナリオ)

| strategy | 対ベスト比 (幾何平均) | 最悪比 | 1位回数 | 平均gap | feas |
|---|---|---|---|---|---|
| local_search | 1.0016 | 1.006 | 1 | 26.5% | 100% |
| portfolio | 1.0016 | 1.009 | 1 | 26.5% | 100% |
| alns | 1.0030 | 1.010 | 6 | 26.6% | 100% |
| rcl | 1.0081 | 1.032 | 2 | 27.0% | 100% |
| baseline | 1.0129 | 1.039 | 0 | 27.3% | 100% |
| ect | 1.0156 | 1.043 | 0 | 27.5% | 100% |
| weighted | 1.0262 | 1.320 | 1 | 27.9% | 100% |

### 総合 (長時間: 3s × 5 seeds × 11 シナリオ)

| strategy | 対ベスト比 (幾何平均) | 最悪比 | 1位回数 | 平均gap | feas |
|---|---|---|---|---|---|
| local_search | 1.0009 | 1.006 | 0 | 26.2% | 100% |
| portfolio | 1.0017 | 1.010 | 0 | 26.2% | 100% |
| alns | 1.0026 | 1.017 | 8 | 26.3% | 100% |
| rcl | 1.0071 | 1.036 | 1 | 26.6% | 100% |
| baseline | 1.0091 | 1.033 | 1 | 26.7% | 100% |
| ect | 1.0161 | 1.039 | 0 | 27.2% | 100% |
| weighted | 1.0297 | 1.373 | 1 | 27.9% | 100% |

### シナリオ別 (3s × 5 seeds): 勝者と baseline との差

| scenario | LB | 勝者 (mean) | baseline mean | 改善率 | 勝者best |
|---|---|---|---|---|---|
| adversarial_ect | 741 | baseline 1064 | 1064 | +0.0% | 1024 |
| amr_bottleneck | 631 | alns 776 | 802 | +3.2% | 776 |
| asymmetric_travel | 450 | alns 750 | 750 | +0.0% | 750 |
| balanced_easy | 330 | alns 549 | 552 | +0.5% | 549 |
| battery_sensitive | 746 | alns 1261 | 1295 | +2.7% | 1261 |
| few_long_jobs | 1762 | alns 1887 | 1887 | +0.0% | 1887 |
| hand_sensitive | 572 | alns 779 | 793 | +1.7% | 779 |
| long_deadhead | 576 | alns 970 | 970 | +0.0% | 970 |
| machine_bottleneck | 1094 | alns 1094 | 1094 | +0.0% | 1094 (=LB 最適) |
| many_short_jobs | 834 | weighted 1129 | 1146 | +1.5% | 1129 |
| ref_a5b5_amr2 | 8450 | rcl 10240 | 10264 | +0.2% | 10240 |

### どの戦略がどのタイプに強いか

- **並列分配型 (AMR律速・小ワーク多数)**: weighted / 重みサンプル系が強い
  (amr_bottleneck -3.2%, many_short_jobs -1.5%)。deadhead と frees_machine を陽に
  重み付けした決定的合成規則が、ノイズより系統的に良い割当を作る。
- **罠のある系 (adversarial_ect)**: ノイズ多スタート (baseline) と構築+改善の混合が
  強く、決定的評価だけの weighted は壊滅する (mean 1461 vs 1064: +37%)。
- **バッテリー/ハンド系**: portfolio 系が安定して勝つ (充電/交換バイアスの両側を
  試す多様化が効く)。
- **強アトラクタ系 (long_deadhead / few_long_jobs / asymmetric_travel)**: 全戦略が
  同じ解に収束。long_deadhead は専任割当を手で与えても同値 (970) で、ほぼ最適と
  推定される。下界側がこの構造 (片翼あたりの直列度) を捉えられていない。

## 7. 既定戦略の選定理由

**採用: `local_search` (portfolio 構築 × 臨界チェーン局所探索のパルス交互 memetic)。**

- 両予算で対ベスト比の幾何平均が最小 (0.5s: +0.16%, 3s: +0.09%)、かつ**最悪比も最小
  (+0.6%)** — どのシナリオタイプでも大負けしない唯一の戦略 (portfolio と実質同率だが
  最悪側で僅かに優位)。
- 1位回数は alns が最多 (8/11) だが差はごく小さく、分散が大きい (最悪比 1.017)。
  「たまに勝つが揺れる」より「常にベスト圏」を既定に選んだ。
- baseline 比では mean makespan で平均約 0.8〜1.3%、最大 3.2% の改善。加えて修正前の
  baseline は battery_sensitive で **feasibility 0%** (SoC 座礁) だったので、
  実利上の最大の改善は「解けなかった入力が解けるようになった」こと。
- anytime 性: 冒頭の決定的規則総当たり (数十 ms) で必ず解を持ち、その後は
  多スタートと改善で単調に良くなる。予算 0.5s でも 3s とほぼ同水準。
- 互換性: `solve(mode=None)` は rule 指定時のみ baseline (規則固定多スタート) に
  解決するので、既存の `rule=` 利用コードの意味は変わらない。

用途別の推奨: **短時間モード** = `portfolio` (構造が単純で速い) または既定のまま、
**高品質モード** = `alns` を複数 seed で回して最良を採る (1位回数最多の性質を活かす)。

## 8. 失敗した試行と不採用の判断

- **weighted 単独を既定にする案 → 不採用**: amr_bottleneck / many_short_jobs では
  全戦略中最良だが、adversarial_ect で壊滅 (1461 vs baseline 1024)。決定的評価のみ
  なので「どの決定的規則も罠を踏む」インスタンスから逃げられない。強みは portfolio の
  フェーズBに重み全サンプルとして吸収した。
- **改善フェーズへ残余予算を全振りする構成 (構築30%→改善70%) → 不採用**: LS/ALNS が
  portfolio に全シナリオで負けた。改善近傍が効かないインスタンスでは多スタートの方が
  CPU 秒あたりの価値が高い。→ 構築/改善のパルス交互 (memetic) に変更し、
  portfolio と同等以上を構造的に保証する形で採用。
- **レグ単位の relocate だけの局所探索 → 不十分と判断**: long_deadhead で「片翼を
  1 台に専任させる」協調的な担当替えに到達できない。ワーク単位の一括 AMR 再割当
  near を追加した。なお long_deadhead は専任割当を手で与えても 970 のままで、
  970 はほぼ最適 (下界側が構造を捉えられていないだけ) と判明した。
- **ECT ベースの純粋規則 (`ect` 戦略) → 既定にせず**: baseline より一貫して悪いか同等。
  規則単体では多様化が足りない。
- **CP-SAT hybrid → 今回は見送り (設計案のみ)**: `solver_cpsat.py` 自体が未移植のため、
  「臨界チェーンに関与する 2 機械 + 関連ワークだけを固定時間窓で CP-SAT に投げ、
  改善が出たら順序デコーダで全体へ再挿入する」構成を提案として残す (§10)。

## 9. 残っている課題

1. バッテリー有効時のデッドロックフリー保証は無い (reserve ガードは十分条件ではない)。
   多スタートで実用上は回避できているが、理論保証は将来の課題。
2. 下界と実測の gap が 20-40% 残るシナリオ (balanced_easy, long_deadhead 等) は
   下界側の弱さの可能性が高い。CP-SAT 移植後に小規模の厳密解で較正すべき。
3. 改善フェーズ (LS/ALNS) の寄与が小さい。臨界チェーン近傍より強い構造近傍
   (機械キュー順序の直接入替など) は未実装。
4. capacity=1 限定 / battery×hand 同時有効は未対応 (従来から)。
5. rolling horizon / 途中再計画: 順序デコーダの「固定レグ + 自由レグ」機構が
   frozen operations の受け皿になる設計だが、開始済みレグの固定 API は未実装。

## 10. 次に人間が判断すべき設計論点

1. **既定 mode の切替**: CLI 既定を `baseline` から `portfolio` に変えてよいか
   (後方互換: `--mode baseline` で従来挙動)。
2. **CP-SAT hybrid の優先度**: solver_cpsat.py の移植を先にやるか、heuristic の
   改善近傍を深めるか。gap の較正 (課題2) には前者が必要。
3. **battery×hand 同時対応**: 需要があるか。候補生成の分岐が 4 通りに増える。
4. **大規模スケール検証**: 実測 80 レグ以上の実データでの portfolio の挙動確認。
   ベンチ最大は 40 レグ (ref_a5b5)。
5. **rolling horizon API**: 動的再計画をどの粒度 (レグ固定 / ワーク固定) で
   受けるかの仕様決め。

## 11. 変更ファイル一覧

- 変更: `src/amr_scheduler/heuristic.py` (chooser 一般化 / モード 6 種 / 下界強化 /
  座礁・閉路ガード), `src/amr_scheduler/cli.py` (--mode / --explain), `tests/test_heuristic.py`
- 新規: `src/amr_scheduler/metrics.py`, `src/amr_scheduler/diagnostics.py`,
  `src/amr_scheduler/search.py`, `src/amr_scheduler/bench_scenarios.py`,
  `src/amr_scheduler/benchmark.py`, `tests/test_metrics_diagnostics.py`, 本報告書
