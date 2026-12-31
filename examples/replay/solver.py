"""Synthetic positive control for discount-floor. No model calls or credentials."""

import json
from pathlib import Path

source = Path("price.py").read_text()
fixed = source.replace("return cents - coupon", "return max(0, cents - coupon)")
print(json.dumps({"files": {"price.py": fixed}, "cost_usd": 0}))
