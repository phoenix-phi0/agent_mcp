from __future__ import annotations

import os
from pathlib import Path


def get_home() -> Path:
    value = os.environ.get("EXPROBOT_HOME", "")
    if value != "":
        return Path(os.path.abspath(value))
    return Path.home() / ".exprobot"
