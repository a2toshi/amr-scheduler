# 自然言語 → シナリオ（LLM 翻訳層）

> 状態: 設計ドキュメント。`src/amr_scheduler/llm/` は実装予定（[architecture.md](architecture.md) の手順6）。

## 役割: 翻訳器に限定する

LLM の仕事は **自然言語 → 検証済み Scenario** の翻訳だけ。**最適化はさせない**（解はヒューリスティックが出す）。
この境界を崩すと、LLM が「もっともらしいが不整合な解」を吐いて破綻する。

```
ユーザーの自然言語
   │
   ▼  extract（構造化出力）
Scenario dict ──▶ scenario_from_dict ──▶ validate()
   ▲                                        │
   │            違反あり: エラーを自然言語化   │ 違反なし
   └──────────── repair（再試行） ◀──────────┤
                                            ▼
                             HeuristicSolver で求解 ──▶ Result
```

## パイプライン

1. **extract**: LLM に自然言語を渡し、スキーマ準拠の JSON を**構造化出力**で生成させる。
2. **build**: `loader.scenario_from_dict()` で `RoutingScenario` を組む。
3. **validate**: `scenario.validate()`。違反は全件まとめて `ValueError`。
4. **repair**: 違反メッセージをそのまま自然言語フィードバックとして LLM に戻し、再生成（上限 N 回）。
   `validate()` が「全件・分かりやすい日本語」で返す設計がここで効く（[input_schema.md §3](input_schema.md)）。
5. **slot-filling**: 必須フィールドが欠けていたら「機械は何台ですか?」等と聞き返す対話（非プログラマ向け UX）。

## 構造化出力（壊れた JSON を機械的に排除）

`src/amr_scheduler/schema.py` が dataclass から **`scenario.schema.json`（JSON Schema）** を生成し、
これを LLM のデコード制約に使う。「それっぽいが型の違う YAML」を出力段階で弾ける。

- Ollama: `format` に JSON Schema を渡す
- llama.cpp: GBNF 文法制約
- vLLM: guided decoding（JSON schema）

## 実行ランタイム（プロバイダ非依存）

コードは薄い `LLMClient` インターフェース越しに呼ぶので、ランタイムは後から差し替え可能。
**既定は Ollama + Qwen**（セットアップが最も簡単）。GPU の無い共有相手向けにクラウド API を同じ口で差せる。

```bash
# 既定ランタイム: Ollama
# 1) https://ollama.com からインストール
ollama pull qwen2.5:14b-instruct     # 翻訳タスクにはこのクラスで十分
uv sync --extra llm
uv run amr-sched from-text "AMR2台、A工程を5個、B工程を5個…" --gantt out.html
```

| ランタイム | 向き | 構造化出力 |
|---|---|---|
| Ollama（既定） | 手軽・共有向き | `format` に JSON Schema |
| llama.cpp / GGUF | 細かい制御 | GBNF 文法 |
| vLLM | GPU サーバ・高スループット | guided decoding |
| クラウド API | GPU 無し環境のフォールバック | tool use / JSON mode |

## プロンプト

システムプロンプトは [input_schema.md](input_schema.md) から機械的に構築する（フィールド定義・制約・例）。
スキーマが 1 箇所なので、契約が変わればプロンプトも自動で追随する。

方針:
- 出力は必ずスキーマ準拠の JSON のみ（散文を混ぜない）。
- 単位を明示（時間は秒）。曖昧なら勝手に埋めず slot-filling で確認。
- 移動時間が未指定なら `coords` モードを促す（全ペア手書きを避ける）。
