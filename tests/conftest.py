"""Expose only the isolated worker modules, without loading HA package init."""

import sys
from pathlib import Path

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1] / "custom_components/switchbot_camera/talk"
    ),
)
