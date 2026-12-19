"""Run with python -m analysis BASE_DIRECTORY HEAD_DIRECTORY."""
import argparse
import json
from pathlib import Path

from . import analyze, index_directory


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare bounded local Python source snapshots without executing them.")
    parser.add_argument("base", type=Path)
    parser.add_argument("head", type=Path)
    parser.add_argument("--max-depth", type=int, default=5)
    parser.add_argument("--max-nodes", type=int, default=200)
    args = parser.parse_args()
    try:
        result = analyze(index_directory(args.base), index_directory(args.head),
                         max_depth=args.max_depth, max_nodes=args.max_nodes)
    except (ValueError, OSError, UnicodeError, SyntaxError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
