"""Tests never call a real model: .env may hold live keys (Gemini), which would spend quota and make
results depend on the model. Live model checks run separately: `python -m evals.run --live`."""

import os

os.environ["LLM_MODE"] = "off"
