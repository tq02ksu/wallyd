"""刷写入口必须能在仓库里 import（重构后的路径门禁）。

``firmware/upload_v2.py`` 是 #102 L4 的刷写入口。它的串口 shim 在仓库重构后从
``lib/`` 移到了 ``src/lib/``，但脚本仍按旧的 ``../lib`` 拼路径——结果是一运行就
``ModuleNotFoundError``，而这条路径只有在真机刷写时才会被走到，CI 不覆盖就会一直
潜伏到真机时段。

这里只验证「模块能 import」：``--help`` 在打开串口之前就退出，因此不需要硬件。
真正的刷写与刷后 boot 日志属于 L4，不在本测试的声明范围内。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
UPLOAD = ROOT / "firmware" / "upload_v2.py"


def test_upload_v2_help_runs_from_any_cwd(tmp_path: Path):
    result = subprocess.run(
        [sys.executable, str(UPLOAD), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "--port" in result.stdout
