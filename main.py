"""Bothost entry point.

Bothost launches main.py through its own container wrapper and restarts a
process that exits. Keep this entry point alive and let the single orchestrator
schedule closed-candle processing once per hour.
"""

import logging

from orchestrator import run_forever


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run_forever()
