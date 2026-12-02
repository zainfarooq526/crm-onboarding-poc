"""Show the data-quality report on the built-in mismatched records (mock CRMs, no accounts needed).

    python scripts/seed_mismatches.py

Same as `python -m app.quality --demo` from backend/. The records are in app/quality.py.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.argv.append("--demo")

from app.quality import main  # noqa: E402

main()
