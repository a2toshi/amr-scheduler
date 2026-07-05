"""コマンドラインエントリポイント (`amr-sched`).

  amr-sched solve     <scenario.yaml> [--gantt out.html] [--time N] [--rule NAME] [--seed N] [--mode NAME]
  amr-sched from-text "<自然言語>"    [--gantt out.html]   (未実装, llm extra)
"""
from __future__ import annotations

import argparse
import sys

from .checker import check_routing
from .heuristic import HeuristicSolver
from .loader import load_scenario
from .viz import write_gantt_html


def _cmd_solve(args: argparse.Namespace) -> int:
    scn = load_scenario(args.scenario)
    scn.validate()

    solver = HeuristicSolver(scn)
    result = solver.solve(time_limit=args.time, seed=args.seed, rule=args.rule, mode=args.mode)

    print(f"status: {result.status}")
    print(f"runtime: {result.runtime_s:.2f}s")
    if result.makespan is None:
        print("解が見つかりませんでした。", file=sys.stderr)
        return 1

    print(f"makespan: {result.makespan}")
    print(f"best_bound: {result.best_bound}")
    print(f"gap: {result.gap:.2%}" if result.gap is not None else "gap: -")

    errs = check_routing(scn, result)
    if errs:
        print(f"[checker] 違反 {len(errs)} 件:", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
    else:
        print("[checker] 整合性OK")

    if args.gantt:
        write_gantt_html(scn, result, args.gantt)
        print(f"ガントチャートを書き出しました: {args.gantt}")

    return 0 if not errs else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="amr-sched", description=__doc__)
    sub = parser.add_subparsers(dest="command")

    p_solve = sub.add_parser("solve", help="シナリオファイルを解く")
    p_solve.add_argument("scenario", help="シナリオ YAML/JSON ファイル")
    p_solve.add_argument("--gantt", help="ガントチャート HTML の出力先")
    p_solve.add_argument("--time", type=float, default=None, help="計算時間予算[秒](既定10s)")
    p_solve.add_argument("--rule", default=None, help="優先規則を固定する(既定: 多スタートで無作為選択)")
    p_solve.add_argument("--seed", type=int, default=0, help="乱数シード")
    p_solve.add_argument(
        "--mode", default=None, choices=("baseline", "portfolio", "local_search"),
        help="探索戦略 (既定: local_search。--rule 指定時は baseline)",
    )

    sub.add_parser("from-text", help="自然言語からシナリオを生成して解く (未実装, llm extra)")

    args = parser.parse_args(argv)
    if args.command == "solve":
        return _cmd_solve(args)
    if not args.command:
        parser.print_help()
        return 0
    print(f"[amr-sched] '{args.command}' は未実装です (llm extra 導入後に対応)。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
