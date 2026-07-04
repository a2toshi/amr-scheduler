"""コマンドラインエントリポイント (`amr-sched`).

雛形。サブコマンドは移植の進行に合わせて実装する:
  amr-sched solve     <scenario.yaml> [--gantt out.html] [--engine ...] [--time N]
  amr-sched from-text "<自然言語>"    [--gantt out.html]   (llm extra)
"""
from __future__ import annotations

import argparse


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="amr-sched", description=__doc__)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("solve", help="シナリオファイルを解く (実装予定)")
    sub.add_parser("from-text", help="自然言語からシナリオを生成して解く (実装予定)")

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    print(f"[amr-sched] '{args.command}' は未実装です (雛形)。移植中。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
