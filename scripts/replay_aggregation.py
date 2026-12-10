"""Replay offline: ¿otra forma de combinar al comité habría acertado más?

Recombina lo que dijo cada modelo en las preguntas ya resueltas (ver
oraqlo.memory.replay) sin gastar llamadas. Nunca toca la base real: trabaja sobre una
copia.

    python scripts/replay_aggregation.py --db "%LOCALAPPDATA%\\Oraqlo\\data\\oraqlo.db"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from backtest import copy_db

from oraqlo.memory.replay import format_replay, replay
from oraqlo.store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args(argv)
    copy = copy_db(args.db)
    store = Store(copy)
    print(format_replay(replay(store.ledger)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
