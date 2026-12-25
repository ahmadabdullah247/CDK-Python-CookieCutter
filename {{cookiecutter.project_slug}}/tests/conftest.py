import sys
from pathlib import Path

# The Lambda zip puts src/lambdas at the root and src/services as a package; mirror that.
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "src" / "lambdas")]
