from __future__ import annotations

import sys
from pathlib import Path

# 确保 `import app` 可用（backend/ 目录加入 sys.path）
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
