import sys
from pathlib import Path

# companion/ modules import each other as siblings (no package __init__,
# matching how app.py itself is run: `python3 companion/app.py`), so
# tests need the same sys.path setup app.py gets for free.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "companion"))
