"""PART 31 matrix entry point: offline synthetic reference mode only.

Live matrix execution, real cost caps and provider evidence are not implemented.
The implementation and all CLI argument validation live in offline_matrix.
"""
from bench.offline_matrix import main


if __name__ == "__main__":
    raise SystemExit(main())
