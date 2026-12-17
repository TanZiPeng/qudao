"""自检：在本进程内启动模拟上游，然后用 config/demo.json 跑完整流程。

用法: python3 tools/selftest.py [输出目录]
"""
import os
import sys
import threading
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]

import mock_upstream  # noqa: E402
from qudao.cli import main  # noqa: E402

srv = ThreadingHTTPServer(("127.0.0.1", 18080), mock_upstream.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "reports", "selftest")
try:
    code = main(["run", "-c", os.path.join(ROOT, "config", "demo.json"), "-o", out, "-q"])
finally:
    srv.shutdown()
sys.exit(code)
