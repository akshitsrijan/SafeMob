import sys
from pathlib import Path

EDGE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EDGE), str(EDGE.parent / "packages" / "hazard_geo")]
