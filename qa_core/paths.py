"""Where shipped data lives (registry, policies, config, example cohorts, portal, baselines). In a source checkout it is the repository
root; in an installed wheel it is the `qa_agents_data` directory packaged next to the code. QA_DATA_DIR overrides both."""
from __future__ import annotations

import os
from pathlib import Path

_root = Path(__file__).resolve().parents[1]
DATA = Path(os.environ["QA_DATA_DIR"]).resolve() if os.environ.get("QA_DATA_DIR") else (_root if (_root / "registry").is_dir() else _root / "qa_agents_data")
