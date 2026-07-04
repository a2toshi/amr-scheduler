# アーキテクチャ

## 中心思想: 契約（スキーマ）が全てをつなぐ

```
   自然言語 ──▶ LLM(翻訳) ──▶  Scenario スキーマ  ──▶ heuristic / CP-SAT ──▶ Result
                                    │  (契約の正本)              │
                                 validate                      checker(独立検証)
                                    │                            │
                                    └──────────▶ viz(ガント) ◀────┘
```

- **スキーマが唯一のインターフェース**。ユーザー・LLM・ソルバはすべて `RoutingScenario` を介してつながる。
- **LLM の役割は翻訳のみ**（自然言語 → 検証済みスキーマ）。最適化はしない（[llm.md](llm.md)）。
- **既定はヒューリスティック**。CP-SAT は小規模の参照・下界検証用に `[cpsat]` extra として温存。

## モジュール構成

```
src/amr_scheduler/
  scenario.py     … RoutingScenario / WorkType / Leg / RoutingResult + validate()
  loader.py       … YAML/JSON → RoutingScenario（travel 糖衣・count 展開を吸収）
  heuristic.py    … HeuristicSolver（多スタート greedy 前進シミュレーション）＝既定エンジン
  checker.py      … check_routing()（解だけ見て制約違反を再検算する独立チェッカ）
  viz.py          … generate_gantt_html / write_gantt_html（SVG ガント、標準ライブラリのみ）
  schema.py       … dataclass → JSON Schema 生成（LLM 構造化出力の契約）
  solver_cpsat.py … RoutingSolver（CP-SAT 厳密ソルバ、[cpsat] extra）
  cli.py          … amr-sched エントリポイント
  llm/            … 自然言語 → シナリオ（[llm] extra）
```

## 守るべき不変条件

### 1. CP-SAT 非依存の層を保つ

`scenario` / `loader` / `heuristic` / `checker` / `viz` は **ortools を import しない**
（loader は `yaml` のみ追加）。ortools 未インストール（＝ `[cpsat]` extra 無し）でもコアが全機能動く。
これにより NumPy 2.x 競合を避けたい共有相手も最小構成で使える。

### 2. チェッカはソルバから独立

`checker.py` は `scenario` の型のみ import し、`solver`/`heuristic` の内部変数を覗かない。
「解だけ見て検算する第三者」の構図を**構造で**担保する。エンジンを差し替えても同じチェッカで検証できる。

### 3. 拡張は「3 点セット」で lockstep

制約を増やすときは **scenario（データ+validate）／ heuristic（候補生成）／ checker（検算）** を必ず同時に拡張する。
どれか 1 つを欠くと「チェッカが見ていない、もっともらしいが不正な解」という silent hole が生まれる。
例: ハンドチェンジ = `WorkType.hand` + `validate` の整合検査（scenario）、station 迂回候補（heuristic）、
ハンド遷移の検算（checker item 7）を三点同時に追加した。

## ヒューリスティックの仕組み（なぜこの設計か）

- **前進シミュレーション**: 「今スケジュール可能なレグ×AMR」を全列挙し、優先度関数が最小の候補を 1 つ確定、を繰り返す。
  機械 blocking・空走・非重複・（有効時）SoC/ハンドを**候補生成の時点で組み込む**ので、生成解は構造上必ず実行可能。
- **多スタート**: 優先度にランダムなノイズ（レグ／ワーク／充電積極性／ハンド交換忌避）を乗せて何度も構築し、最良を採る。
  1 回目はノイズ無し（純粋な最早完了優先）で決定的なベースラインを取る。
- **スケール根拠**: CP-SAT はレグ数が増えると時間内に実行可能解にすら到達できない（実測: 80 レグ以上で破綻）。
  ヒューリスティックは秒オーダーで 160+ レグまで実行可能解を返す。これが既定エンジンの理由。

## 出力（Result）

`RoutingResult`:
- `status`, `makespan`, `best_bound`, `gap`, `runtime_s`
- `lower_bounds`: machine_load / job_path / amr_busy /（電池時）battery_amr / combined
- `legs`: 各レグ `{leg, work, idx, from, to, amr, pickup, dropoff, [soc_*, charged_before, hand, changed_hand]}`
- `processes`: 各工程 `{work, stage, spot, start, end}`

`checker` と `viz` はこの Result だけを入力に取るので、どのエンジンの出力も同じ経路で検証・可視化できる。
