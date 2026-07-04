## 2. 現状の評価

**ヒューリスティックとして妥当性を説明するには、優先規則が弱い**です。現在の主な判断基準は `dropoff + jitter + charge_adj + hand_adj` です。つまり、「早く終わる候補を優先し、ランダムな揺らぎで探索する」という設計です。これは動きますが、**なぜその候補が良いのかを説明しにくい**です。

---

## 3. 重要な問題点

### 問題1: バッテリー充電後の SoC チェックが不足している可能性が高い

直行候補では、

```python
soc - deadhead - leg.drive_time >= 0
```

を確認しています。ところが、充電迂回候補では、充電器に到達できるかは見ていますが、**充電器から pick 地点へ行き、さらに積載走行を完了できるか**のチェックが見当たりません。実際には、

```python
C - from_charger - leg.drive_time >= 0
```

を確認する必要があります。現状だと、`soc_drop` が負になる候補が生成されうる構造です。これは実行可能性に関わるので、最優先で直すべきです。

修正イメージはこれです。

```python
from_charger = scn.time(charger, leg.pick)
if C - from_charger - leg.drive_time >= 0:
    # 候補生成
```

さらに、初回レグでは充電迂回を禁止しています。これは「満充電スタートだから不要」という思想だと思いますが、`depot → pick → drop` は無理でも `depot → charger → pick → drop` なら可能、という地理条件があり得ます。現実には少ないかもしれませんが、モデルとしては明示的に仕様化した方がよいです。

---

### 問題2: `capacity` が実質未使用

`RoutingScenario` には `capacity` がありますが、`heuristic.py` のレグ表現は常に「1ワーク1レグ」です。AMRが複数ワークを同時に積む状態、つまり `loaded_work_ids` のような状態はありません。`scenario.py` にはAMR容量が定義されていますが、現在のヒューリスティックでは複数積載は表現されていません。

したがって、現状ではどちらかに寄せるべきです。

```python
if scenario.capacity != 1:
    raise NotImplementedError("heuristic solver currently supports capacity=1 only")
```

または、本当に複数積載をやるなら、ヒューリスティックの設計をかなり変える必要があります。複数積載を入れると、候補は「次のレグ」ではなく、「pickup/dropoffイベントの組合せ」になり、状態空間が増えます。今の段階では `capacity=1` に固定する方が妥当です。

---

### 問題3: `_simulate()` が責務を持ちすぎている

現在の `_simulate()` は、以下を全部やっています。

| 役割         | 現在の担当                          |
| ---------- | ------------------------------ |
| 状態管理       | `_simulate()`                  |
| 候補生成       | `_simulate()`                  |
| バッテリー制約処理  | `_simulate()`                  |
| ハンド交換処理    | `_simulate()`                  |
| 機械占有処理     | `_simulate()`                  |
| 候補選択       | `priority_key` と `_simulate()` |
| 結果整形       | `_simulate()`                  |
| makespan計算 | `_simulate()`                  |

これはClaude Codeが生成するコードとしては自然ですが、人間が改善していくには重いです。特に、候補生成と状態更新が密結合しているため、「優先ルールだけ差し替えて比較する」「充電だけ別ルールにする」「機械ボトルネック優先を入れる」といった改修がやりにくいです。

最低でも次に分けた方がよいです。

```text
State
CandidateGenerator
PriorityRule
StateTransition
Evaluator
ResultBuilder
```

現状の `_Candidate` は良い出発点です。ここに後述する特徴量を足し、`priority_key` を複数実装できる形にすると改善しやすくなります。

---

### 問題4: 優先規則が「早く終わる順 + ノイズ」に偏っている

現在の key は概ね次です。

```python
return (
    c.dropoff + jitter + charge_adj + hand_adj,
    0 if not c.is_arrival else 1,
    c.pickup,
    c.amr,
)
```

つまり主目的は候補レグの `dropoff` を早くすることです。これは Earliest Completion Time 系のルールです。悪くはありませんが、AMRスケジューリングではこれだけだと弱いです。

例えば、次の判断が入っていません。

| 判断                 | 現状                      |
| ------------------ | ----------------------- |
| 後続工程が長いワークを優先      | なし                      |
| ボトルネック機械に向かうワークを優先 | なし                      |
| AMR空走を減らす          | 間接的にしか見ていない             |
| 機械を遊ばせない           | 間接的にしか見ていない             |
| 直前機械を早く解放する        | 弱い                      |
| 同一ハンドの連続処理         | `hand_bias` のランダム補正のみ   |
| 充電を戦略的に行う          | `charge_bias` のランダム補正のみ |

したがって、このコードは「解ける」けれど、**ヒューリスティックの設計思想が薄い**です。

---

### 問題5: 機械占有の扱いが保守的

`machine_busy` が `True` の機械には、搬入候補を作らない構造になっています。これは「機械spotはバッファ容量1で、加工後もAMRが取りに来るまで占有する」というモデルなら妥当です。候補生成でも `is_arrival and machine_busy.get(leg.drop, False)` の場合に候補をスキップしています。

ただし、これはかなり保守的です。なぜなら、あるワークの将来の搬入を決めた瞬間に、その機械が「予約済み」になり、他ワークの候補生成から消えるからです。ノイズ付き greedy では、実時刻上はもっと早く入れられる別ワークがあっても、先に選ばれた候補が機械をロックしてしまう可能性があります。

この設計が悪いというより、**「機械ごとのキューを持たず、1個先だけ予約する構成」**だと理解した方がよいです。改善するなら、機械に対して `machine_available_time` を持ち、「その機械に入るなら最早でいつ入れるか」を計算する方式に寄せる方が自然です。

---

### 問題6: 出力からAMRの実稼働を復元しにくい

`legs_out` には `pickup` と `dropoff` は出ていますが、AMRがいつ前地点を出発したか、どれだけ空走したか、ハンド交換ステーションにいつ寄ったか、充電区間がどのAMRのものか、などが明示されていません。充電した場合だけ `charge_arrival` は出ますが、充電終了、充電器からpickまでの移動、空走時間の内訳は弱いです。

これは改善評価にかなり効きます。今後見たい指標は、例えば次です。

```text
AMR utilization
deadhead ratio
loaded travel ratio
waiting for work
waiting for machine
hand-change count
charge count
charger utilization
machine occupancy including load/unload
```

このためには、搬送レグだけでなく、AMRイベントを別に出した方がよいです。

```python
amr_events = [
    {"amr": 0, "type": "deadhead", "from": "D", "to": "S1", "start": 0, "end": 10},
    {"amr": 0, "type": "pickup", "work": 2, "spot": "S1", "start": 10, "end": 15},
    {"amr": 0, "type": "loaded_move", ...},
    {"amr": 0, "type": "dropoff", ...},
]
```

これがないと、ヒューリスティック改善時に「なぜ良くなったか」を説明しにくいです。

---

### 問題7: gap の定義がやや微妙

現在は、

```python
gap = abs(best_ms - bound) / max(1, abs(best_ms))
```

です。

これは一応「incumbent基準のgap」としてあり得ますが、下界との比較として説明するなら、普通は次の方が分かりやすいです。

```python
gap_to_lb = (best_ms - bound) / max(1, bound)
```

また、`abs` は外した方がよいです。もし `bound > best_ms` になった場合、それは「良い解」ではなく、**下界計算が壊れているか、スケジュールの実行可能性が壊れている**ことを示します。`abs` を使うとその異常を隠します。

---

## 4. 改善の優先順位

優先順位を付けるならこうです。

### 最優先: correctness 修正

まず、ここです。

1. `scenario.validate()` を `HeuristicSolver.__init__()` か `solve()` の最初で呼ぶ
2. `capacity != 1` を明示的に未対応にする
3. 充電迂回候補で `C - from_charger - leg.drive_time >= 0` をチェックする
4. `gap` の `abs` を外し、分母を `bound` にするか、少なくとも定義を明示する
5. バッテリー有効時・ハンド有効時・両方無効時の小ケースをテストする

`scenario.py` 側ではバッテリーとハンド交換の同時有効化を未対応として弾いているので、この割り切りは維持してよいです。

---

### 次点: Candidate を豊かにする

今の `_Candidate` に、ヒューリスティック判断用の特徴量を足すべきです。

例えば、

```python
@dataclass(frozen=True)
class _Candidate:
    work_id: int
    seq: int
    leg_id: int
    amr: int
    pickup: int
    dropoff: int
    is_arrival: bool

    deadhead: int
    loaded_drive: int
    wait_for_work: int
    wait_for_machine: int
    remaining_work: int
    frees_machine: bool
    target_machine_load: int
    charge_before: bool = False
    changed_hand: bool = False
```

これにより、優先規則を明示できます。

例えば、

```python
score =
    a * dropoff
  + b * deadhead
  + c * wait_for_machine
  - d * remaining_work
  - e * bottleneck_pressure
  + f * hand_change_penalty
  + g * charge_penalty
```

この形にすると、「なぜこの候補を選んだのか」を説明できます。

---

### 次点: ランダムノイズではなく RCL にする

今は `dropoff` にランダムノイズを足して探索しています。これは簡単ですが、ノイズスケールが大きいと、かなり悪い候補も選びます。

改善するなら、GRASP風にします。

```text
候補をscore順に並べる
上位k個、または best_score + threshold 以内を RCL とする
RCL からランダムに選ぶ
これを複数回繰り返す
```

この方が「良い候補群の中で探索する」ので、ランダム性が制御しやすいです。

```python
cands.sort(key=score)
rcl = cands[:k]
best = rng.choice(rcl)
```

あるいは softmax でもよいです。

```python
P(c) ∝ exp(-score(c) / temperature)
```

初心者段階なら RCL の方が実装・説明ともに楽です。

---

### 次点: 複数の名前付き priority rule を作る

今は `key()` が1種類で、ランダムパラメータだけ変えています。これだと比較しにくいです。

まず、以下を明示的に作るとよいです。

| ルール                 | 内容               |
| ------------------- | ---------------- |
| ECT                 | `dropoff` 最小     |
| Nearest AMR         | `deadhead` 最小    |
| MWKR                | 残作業量が大きいワーク優先    |
| Bottleneck-first    | 混む機械へ向かうワーク優先    |
| Free-machine-first  | 現在の機械を解放できる搬送を優先 |
| Hand-grouping       | ハンド交換を避ける        |
| Charge-conservative | SoC余裕が小さい候補を避ける  |

その上で、multi-start では「ルールの重み」を変えます。

```python
weights = {
    "dropoff": 1.0,
    "deadhead": 0.3,
    "remaining_work": -0.5,
    "bottleneck": -0.4,
    "hand_change": 1.0,
}
```

これなら、実験で「どの判断が効いたか」を確認できます。

---

### 次点: local search を追加する

現在は構成的 greedy の繰り返しだけで、local search はありません。改善するなら、まずは小さくてよいです。

最初に入れるべき近傍はこの2つです。

| 近傍       | 内容                       |
| -------- | ------------------------ |
| relocate | あるレグを別AMRへ移す             |
| swap     | 同じAMR内、または近い時刻のレグ順を入れ替える |

ただし、今の `_simulate()` は「完成スケジュールから再評価する decoder」ではなく、「逐次的に候補を選ぶ simulator」です。local search を入れるなら、先に **解表現** を作る必要があります。

例えば、

```python
solution = {
    amr_id: [leg_id_1, leg_id_2, leg_id_3]
}
```

を持ち、その順序を decoder で時刻化する構成にします。

現状の構成のまま local search を足すより、まずは **constructive greedy の品質改善**を優先した方がよいです。
