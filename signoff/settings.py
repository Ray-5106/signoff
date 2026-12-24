"""Every number you may want to tune, in one place.

Each can be overridden under `env:` in submission.yaml, which is how the
experiments in the write-up are run: same code, one setting changed.
"""

from __future__ import annotations

import os


def _number(name: str, default: float) -> float:
  try:
    return float(os.environ.get(name) or default)
  except ValueError:
    return default


def _flag(name: str, default: bool) -> bool:
  value = os.environ.get(name)
  return default if value in (None, "") else value.lower() in ("1", "true", "yes", "on")


# Reasoning effort of each role. Empty means the engine's default for the model.
MAKER_EFFORT = os.environ.get("MAKER_EFFORT") or os.environ.get("REASONING_EFFORT") or ""
CHECKER_EFFORT = os.environ.get("CHECKER_EFFORT") or MAKER_EFFORT

# The four parts of the method. Turning one off gives an ablation run.
USE_INDEX = _flag("USE_INDEX", True)  # read the data room before the model starts
USE_GATE = _flag("USE_GATE", True)  # refuse to finish while files are missing
USE_LEDGER = _flag("USE_LEDGER", True)  # requirements register with citation audit
CHECK_ROUNDS = int(_number("CHECK_ROUNDS", 1))  # independent checks (0 turns it off)

GATE_ROUNDS = int(_number("GATE_ROUNDS", 5))  # times a finish may be sent back
MAX_RESTARTS = int(_number("MAX_RESTARTS", 3))  # new engineers after a dead model
FIRST_DRAFT_TURN = int(_number("FIRST_DRAFT_TURN", 24))  # remind when no file yet
CHECKER_TURNS = int(_number("CHECKER_TURNS", 45))

# Spending guard for one task, at list prices. The run wraps up at the limit.
MAX_USD = _number("MAX_USD", 12.0)
# The contest stops a task at 100 million tokens, input and output together. It
# does not say whether cached input counts, so count it and stay well below.
MAX_TOKENS = _number("MAX_TOKENS", 80e6)

# Free API tiers allow a few calls a minute; pace them instead of failing.
SECONDS_BETWEEN_CALLS = _number("SECONDS_BETWEEN_CALLS", 0.0)
MAX_RETRIES = int(_number("MAX_RETRIES", 14))

# Shares of the task's time left when each phase must end.
MAKE_UNTIL = 0.35
CHECK_UNTIL = 0.20
CLOSE_SEC = 240  # kept for the closing summary (less on a short task)

# USD for a million tokens: input, cached input, output. Used for the spending
# guard and the cost log; models without a price have no guard. The first name
# found in the model id wins, so longer names come first.
PRICES = {
    # The contest's locked table for sponsored models (Kaggle, "Model Pricing
    # Clarification", read on 25 December 2026).
    "gemini-4-carbon": (4.00, 0.20, 20.00),
    "gemini-4-neon": (3.00, 0.15, 15.00),
    "gemini-4-hydrogen": (1.50, 0.075, 7.50),
    "gemini-4-argon": (4.00, 0.20, 20.00),
    "gemini-3.8-flash": (1.50, 0.15, 7.50),
    "gemini-3.1-pro-preview": (2.00, 0.20, 12.00),
    "gemma-4-26b": (0.15, 0.015, 0.60),
    "claude-opus-5-5": (4.00, 0.20, 20.00),
    "gpt-oss-120b": (0.09, 0.09, 0.36),
    "glm-5.2": (1.40, 0.14, 4.40),
    "llama-4-maverick": (0.35, 0.35, 1.15),
    # Practice models at their providers' list prices, same day.
    "gemini-helium": (1.50, 0.075, 7.50),
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),
    "gemini-3.1-flash-lite": (0.25, 0.025, 1.50),
    "kimi-k2.5": (0.60, 0.60, 3.00),
    "glm-5": (1.00, 1.00, 3.20),
    "minimax-m2.5": (0.30, 0.30, 1.20),
}

# Models that take no pictures: the look tool is not offered to them.
BLIND = ("gpt-oss", "glm-5", "deepseek", "minimax-m2", "nemotron-3-nano")


def price(model: str) -> tuple[float, float, float] | None:
  """List price of a model, or None when it is not in the table."""
  return next((p for name, p in PRICES.items() if name in model.lower()), None)


def sees(model: str) -> bool:
  """Whether a model accepts pictures."""
  return not any(name in model.lower() for name in BLIND)
