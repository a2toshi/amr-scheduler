# amr-scheduler

AMRの走行シナリオを最適化し、全ワーク完了時刻を最小化するスケジューラ

- **入力**: シナリオ（YAML/JSON、または自然言語）。契約は [docs/input_schema.md](docs/input_schema.md)。
- **求解**: 既定は構築（規則ポートフォリオ多スタート）と臨界チェーン局所探索を交互に回す
  memetic ヒューリスティック。`--mode` で baseline / portfolio に切替可能。CP-SAT 厳密ソルバは任意 extra。
- **検証**: ソルバ非依存の独立チェッカが、出た解だけを見て制約違反を再検算。
- **出力**: スケジュール＋ SVG ガントチャート。

## セットアップ

依存管理は [uv](https://docs.astral.sh/uv/)。**system Python を使うこと**
（conda の NumPy 2.x は ortools と競合するため。CP-SAT extra を使う場合は特に重要）。

```bash
uv sync                 # コア (heuristic + loader + viz)
uv sync --extra cpsat   # + CP-SAT 厳密ソルバ (ortools)
uv sync --extra llm     # + 自然言語入力 (LLM 翻訳層)
uv sync --extra dev     # + pytest
```

## 使い方

```bash
# シナリオファイルを解いてガントを書き出す
uv run amr-sched solve scenarios/hand_demo.yaml --gantt out.html

# 探索戦略・時間予算・シードの指定
uv run amr-sched solve scenarios/hand_demo.yaml --mode portfolio --time 5 --seed 1

# 自然言語から (LLM extra が必要; 実装予定)
uv run amr-sched from-text "AMR2台、A工程とB工程を各3個…" --gantt out.html
```

## 構成

```
src/amr_scheduler/
  scenario.py   … 入力データモデル + validate（CP-SAT 非依存）
  loader.py     … YAML/JSON → RoutingScenario（糖衣を吸収）
  heuristic.py  … 既定エンジン（イベント駆動構築 + baseline/portfolio/local_search）
  search.py     … 順序デコーダ / 局所探索（local_search モードの実体）
  checker.py    … 独立チェッカ（解だけ見て検算）
  metrics.py    … 解の品質指標（空走率・稼働率・待ち 等、内部/テスト用）
  diagnostics.py … makespan の決定要因（クリティカルチェーン）分析、local_search の近傍選定に使用
  viz.py        … SVG/HTML ガント（標準ライブラリのみ）
  schema.py     … dataclass → JSON Schema 生成（LLM 構造化出力の契約）
  solver_cpsat.py … CP-SAT 厳密ソルバ（[cpsat] extra）
  llm/          … 自然言語 → シナリオ（[llm] extra）
scenarios/      … 例シナリオ（YAML）
tests/          … pytest
docs/           … 契約・モデル定義・アーキテクチャ・LLM 利用
```

## ドキュメント

- [docs/input_schema.md](docs/input_schema.md) — 入力契約（正本）
- [docs/model.md](docs/model.md) — 問題定義・制約・下界
- [docs/architecture.md](docs/architecture.md) — モジュール不変条件と設計判断
- [docs/llm.md](docs/llm.md) — 自然言語入力（Qwen 等）の導入と修復ループ
