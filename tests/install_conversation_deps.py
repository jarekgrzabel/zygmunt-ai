"""Install only the conversation requirements for the HA version under test."""

import json
import subprocess
import sys
from pathlib import Path

import homeassistant

if __name__ == "__main__":
    path = Path(homeassistant.__file__).parent / "components/conversation/manifest.json"
    requirements = json.loads(path.read_text(encoding="utf-8")).get("requirements", [])
    if requirements:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", *requirements], check=True
        )
