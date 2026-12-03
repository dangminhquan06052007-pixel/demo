from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
SHOT_DIR = DATA_DIR / "screenshots"
DIFF_DIR = DATA_DIR / "diffs"
STATIC_DIR = BASE_DIR / "static"
for d in (SHOT_DIR, DIFF_DIR):
    d.mkdir(parents=True, exist_ok=True)

NAV_TIMEOUT_MS = 30_000       # page navigation timeout
SESSION_DEADLINE_S = 420      # max wall time for one test session
MAX_TARGETS = 24              # browser x device combinations per session
MAX_LIVE = 3                  # concurrent interactive sessions
LIVE_IDLE_S = 300             # close idle interactive sessions