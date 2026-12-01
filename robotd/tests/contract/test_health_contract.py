"""GH-89：Health 必须能表达设备级打开/握手失败原因。"""

from __future__ import annotations

import json
from pathlib import Path

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"


def test_health_declares_nullable_device_error():
    spec = json.loads((CONTRACTS / "generated" / "openapi.json").read_text(encoding="utf-8"))
    health = spec["components"]["schemas"]["Health"]
    field = health["properties"]["device_error"]
    assert field["type"] == "string"
    assert field["nullable"] is True
    assert "device_error" not in health.get("required", [])
