"""Settings shared by every module. Change values here, not in the code."""
from datetime import date
from pathlib import Path

SEED = 42

ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
SOURCE_CSV = DATA_DIR / "music_connections_expanded.csv"

# Policy (authoritative business rules)
MIN_YEAR = 1900
MAX_YEAR = date.today().year
ALLOWED_CONNECTION_TYPES = {"Member", "Collaborator"}
REQUIRED_BAND_FIELDS = ["genre", "formed_year"]

# Soft heuristics (suspicious, not violations)
FUZZY_THRESHOLD = 85        # rapidfuzz ratio on normalized names
UNUSUAL_YEAR_BEFORE = 1950  # valid, but rare in this catalog
COLLISION_SPAN_YEARS = 30   # one artist name across bands formed this far apart

# Agent
GEMINI_MODEL = "gemini-3.1-flash-lite"
CONFIDENCE_THRESHOLD = 0.85  # >= recommended, < escalated
MAX_TOOL_STEPS = 6
REQUEST_DELAY_SECONDS = 4.0  # pacing for a free-tier key; set 0 on a paid key
