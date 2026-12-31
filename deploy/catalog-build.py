"""Render the shared published curriculum manifest."""

import json
from pathlib import Path
import runpy
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
builder = runpy.run_path(str(Path(__file__).with_name("build-deb.py")))
catalog = builder["published_catalog"]()
print(json.dumps(catalog, default=builder["encode_path"], ensure_ascii=False, sort_keys=True, separators=(",", ":")))
