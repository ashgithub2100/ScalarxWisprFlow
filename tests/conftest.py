import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os

# Tests talk to the app as "testclient", not 127.0.0.1; most of them check FormBol itself, not the
# licence gate, so run them as a local demo. tests/test_licence.py turns this off where it matters.
os.environ.setdefault("FORMBOL_OPEN", "1")
