"""Follow ONE news item through the real code of every backend service, offline.

    python tutorial/sample_flow/run.py          run all four steps
    python tutorial/sample_flow/run.py 4        run one step (it reads the files earlier steps saved)

Safe to run at any time: it never reads .env, never opens the real database or Redis, and never calls
Zerodha, the AI vendors or the internet. Only those outside systems are faked; everything else is the
services' own code. Each step's input and output is saved as JSON in tutorial/sample_flow/out/.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
STEPS = {
    "1": ("news-signals", "step1_news.py"),
    "2": ("kite-connect-analysis", "step2_kite.py"),
    "3": ("analysis-service", "step3_analysis.py"),
    "4": ("ai-trade-decision-service", "step4_decide.py"),
}
# Every service has its own package called "app", so each step needs its own process and .venv.
KEEP = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH")


def main() -> int:
    chosen = sys.argv[1:] or list(STEPS)
    (HERE / "out").mkdir(exist_ok=True)
    for number in chosen:
        if number not in STEPS:
            sys.exit(f"unknown step {number!r}: choose from {', '.join(STEPS)}")
        folder, script = STEPS[number]
        service = ROOT / folder
        # A clean environment: no setting from this PC can leak into the sample run.
        env = {k: v for k, v in os.environ.items() if k.upper() in KEEP}
        env |= {"PYTHONPATH": str(service), "PYTHONUTF8": "1", "SAMPLE_OUT": str(HERE / "out")}
        print(f"\n{'=' * 78}\nSTEP {number}  {folder}\n{'=' * 78}", flush=True)
        done = subprocess.run([str(service / ".venv/Scripts/python.exe"), str(HERE / script)], cwd=HERE / "out", env=env)
        if done.returncode:
            return done.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
