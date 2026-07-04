# 入力スキーマ（走行シナリオの契約）

本書は入力の**契約の正本**。ユーザー・LLM・ソルバの共通インターフェース。

- **ユーザー**: 手書きできる YAML
- **LLM**: 自然言語からの翻訳ターゲット
- **ソルバ**: `HeuristicSolver` / `RoutingSolver` が読む `RoutingScenario`

対応実装: [src/amr_scheduler/scenario.py](../src/amr_scheduler/scenario.py)（dataclass + `validate`）、
[src/amr_scheduler/loader.py](../src/amr_scheduler/loader.py)（YAML/JSON → dataclass、糖衣を吸収）。

## 1. 完全な YAML 例

```yaml
name: my_factory                 # 表示用の名前

# --- トポロジ ---
spots: [Storage, A1, B1, Washer, HandStation]
depot: Storage                   # AMR の始点

travel_mode: matrix              # "matrix" | "coords"
travel:                          # matrix: 対称なら片方向だけ書けば逆方向を補完
  - [Storage, A1, 30]
  - [Storage, B1, 30]
  - [A1, Washer, 25]
  - [B1, Washer, 25]
  - [Storage, HandStation, 15]
  - [Washer, HandStation, 20]
# coords モードなら travel の代わりに座標と速度から自動生成:
# travel_mode: coords
# coords: {Storage: [0, 0], A1: [10, 5], B1: [10, -5], Washer: [20, 0]}
# speed: 1.0                     # 距離 / speed を移動時間[s]に丸める

# --- ワーク ---
works:
  - name: A
    count: 5                     # 個体数（loader が count 個へ展開）
    hand: gripper_A              # 必要ハンド（省略時 "default"）
    stages:                      # (機械 spot, 加工時間[s]) の順序列
      - [A1, 600]
      - [Washer, 40]
    route_start: Storage         # 省略時 depot
    route_end: Storage           # 省略時 depot
  - name: B
    count: 5
    hand: gripper_B              # A と違うので A↔B 切替時にハンド交換が要る
    stages:
      - [B1, 600]
      - [Washer, 40]

# --- AMR / ハンドリング ---
amr:
  count: 2
  capacity: 1                    # 本バージョンは 1 固定（同時 1 ワーク）
handling_time: 180               # 積み下ろし各所要 H[s]

# --- バッテリー（任意ブロック。省略 = 無効） ---
battery:
  enable: false
  charger: HandStation
  charger_count: 1               # 同時充電可能台数 k
  capacity: 3600                 # 満充電で走れる移動時間[s]
  charge_time: 600               # 1 回の充電所要[s]

# --- ハンドチェンジ（任意ブロック。省略 = 無効） ---
hand_change:
  enable: true
  station: HandStation           # ハンド交換ステーション spot
  change_time: 120               # 1 回の持ち替え所要[s]
```

## 2. フィールド一覧

### トポロジ

| フィールド | 型 | 既定 | 説明 |
|---|---|---|---|
| `name` | str | — | 表示用 |
| `spots` | list[str] | — | 全スポット id（depot・各機械・station 等を含む） |
| `depot` | str | — | AMR 始点。`spots` に含めること |
| `travel_mode` | `matrix`\|`coords` | `matrix` | 移動時間の与え方 |
| `travel` | list[[from,to,sec]] | — | matrix 時。対称なら片方向のみで可 |
| `coords` | dict[str,[x,y]] | — | coords 時。各 spot の座標 |
| `speed` | float | 1.0 | coords 時。距離 / speed → 移動時間 |

loader は最終的に、**関与スポット間の全有向ペア**を持つ `travel: dict[(str,str),int]` を組み立てる
（`validate()` がこれを要求）。関与スポット = depot ∪ 各 stage の spot ∪ route_start/end ∪ charger ∪ hand_station。

### ワーク（`works[]`）

| フィールド | 型 | 既定 | 説明 |
|---|---|---|---|
| `name` | str | — | ワーク種名 |
| `count` | int | 1 | 個体数。loader が個体ごと 1 要素へ展開 |
| `stages` | list[[spot,ptime]] | — | (機械 spot, 加工時間[s]) の順序列 |
| `hand` | str | `"default"` | 運搬に必要なハンド種（§5） |
| `route_start` | str? | depot | ワークの入口 spot |
| `route_end` | str? | depot | ワークの出口 spot |

### AMR / ハンドリング

| フィールド | 型 | 既定 | 説明 |
|---|---|---|---|
| `amr.count` | int | — | AMR 台数（≥1） |
| `amr.capacity` | int | 1 | 積載量（本バージョン 1 固定） |
| `handling_time` | int | 180 | 積み下ろし時間 H[s]（0 で無効） |

### バッテリー（`battery`、任意）

| フィールド | 型 | 既定 | 説明 |
|---|---|---|---|
| `enable` | bool | false | 有効化 |
| `charger` | str | — | 充電器 spot（有効時必須） |
| `charger_count` | int | 1 | 同時充電台数 k |
| `capacity` | int | 0 | 満充電の走行可能時間[s]（有効時 >0） |
| `charge_time` | int | 0 | 1 回の充電所要[s] |

### ハンドチェンジ（`hand_change`、任意）

| フィールド | 型 | 既定 | 説明 |
|---|---|---|---|
| `enable` | bool | false | 有効化 |
| `station` | str | — | ハンド交換ステーション spot（有効時必須） |
| `change_time` | int | 0 | 1 回の持ち替え所要[s] |

## 3. 検証（`validate()`）の契約

`validate()` は求解の前に走り、**違反を全件まとめて 1 つの `ValueError`** で送出する。
LLM 連携では、この違反メッセージ列をそのまま自然言語フィードバックにして修復ループを回す（[llm.md](llm.md)）。

主な検査:
- `depot` / `charger` / `hand_station` が `spots` にある、`spots` に重複なし。
- `amr_count ≥ 1`, `capacity ≥ 1`, `handling_time ≥ 0`, `works` が非空。
- 各 stage の spot が `spots` にあり加工時間が非負。`route_start/end` も spots 内。
- 関与スポット間の**全有向ペア**の travel が登録済み。
- バッテリー有効時: charger 指定・`capacity > 0`・`charge_time ≥ 0`・`charger_count ≥ 1`。
- ハンドチェンジ有効時: station 指定・`change_time ≥ 0`。
- 整合性: `works` に 2 種以上の `hand` があるのに `hand_change` 無効なら弾く
  （実機で持ち替えが要るのに解が無視する silent hole の防止）。

## 4. 表現できること / できないこと

**できる**: 複数ワーク種・複数個体・複数 AMR、固定経路の多段搬送、機械 blocking（仮置きなし）、
ハンドリング時間、デッドヘッド（順序依存の空走）、任意始点/終点、バッテリー、ハンドチェンジ。

**できない（現バージョン）**: 積載量 ≥ 2、ストッカ占有の分離、機械側の段取り替え、
時間帯で変わる移動時間、確率的な加工時間。
**バッテリーとハンドチェンジの同時有効化**も未対応（SoC を寄り道経路に通す結合モデルが要る。`validate()` が弾く）。

## 5. ハンドチェンジのモデル

グリッパ（ハンド）持ち替えを、**専用ステーションでのみ可能**な形でモデル化する。充電の寄り道と同型だが容量制約なし。

1. 各ワーク種は必要な `hand` を 1 つ持つ（既定 `"default"`）。
2. 各 AMR は現在装着中のハンドを状態として持つ。
3. 次に運ぶワークの `hand` が現在と**違う**場合、積地へ向かう前に `station` へ迂回。
   追加コスト = `τ(現在地→station) + change_time + τ(station→積地)`。
4. **一致**する場合は通常デッドヘッドのみ（迂回なし）。
5. **初回無料**: 各 AMR の最初の割当は整備済み想定で、寄り道なし・時間 0 でハンドを装着。
6. 容量制約なし。

| | 充電（寄り道） | ハンドチェンジ（寄り道） |
|---|---|---|
| 発生 | 任意（直行との 2 択を探索） | 強制（不一致なら必須／一致なら不可） |
| 消費 | SoC を消費・回復 | 状態を上書きするだけ |
| 共有リソース | 容量 k の区間管理 | なし |

波及先は [architecture.md](architecture.md) の「拡張は 3 点セット」を参照。
