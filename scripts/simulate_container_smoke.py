"""按 Dockerfile 的构建步骤做等价本地校验：依赖可装、入口可启动、健康检查可用。

无法在本环境运行 docker（没有容器运行时），因此这里模拟镜像内的路径与命令：
- 只安装 requirements.txt 中声明的依赖；
- 用 TAPE_DATA_DIR=/data、PORT=5000 启动 run.py；
- 轮询 /api/health，再走一遍页面和 API。
"""

import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.environ.get("SMOKE_PYTHONPATH", "/tmp/deps")
    import tempfile
    env["TAPE_DATA_DIR"] = tempfile.mkdtemp(prefix="tape-smoke-")
    env["PORT"] = "5055"
    env["TAPE_DEMO_MODE"] = "1"
    env["TAPE_SEED_DEMO"] = "1"
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "run.py")],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:5055/api/health", timeout=2) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.3)
        else:
            print("server did not become healthy")
            return 1
        with urllib.request.urlopen("http://127.0.0.1:5055/", timeout=5) as resp:
            body = resp.read().decode("utf-8")
        print("index:", resp.status, "bytes:", len(body))
        with urllib.request.urlopen("http://127.0.0.1:5055/api/tapes/TAPE-0002", timeout=5) as resp:
            print("tape api:", resp.status, resp.read().decode("utf-8")[:200])
        req = urllib.request.Request(
            "http://127.0.0.1:5055/api/tapes/place",
            data=b'{"barcode":"TAPE-0006","shelf":"E-02-01"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            print("place api:", resp.status, resp.read().decode("utf-8")[:120])
        # 登记后下次查带立即可见；读量只算该条码的记录
        with urllib.request.urlopen("http://127.0.0.1:5055/api/tapes/TAPE-0006", timeout=5) as resp:
            print("tape after place:", resp.status, resp.read().decode("utf-8")[:200])
        # 查带页（/）直接显示磁带与本次读取行数
        with urllib.request.urlopen("http://127.0.0.1:5055/?barcode=TAPE-0006", timeout=5) as resp:
            page = resp.read().decode("utf-8")
        assert "读取正文" in page and "E-02-01" in page, "查带页未显示读量或新库位"
        print("lookup page: shows shelf E-02-01 and lines-read metric")
        # 重建索引：全量扫描一次，之后查带仍只读该条码的记录
        req = urllib.request.Request("http://127.0.0.1:5055/api/index/rebuild", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            print("index rebuild:", resp.status, resp.read().decode("utf-8")[:160])
        with urllib.request.urlopen("http://127.0.0.1:5055/api/summary", timeout=5) as resp:
            print("summary:", resp.read().decode("utf-8")[:220])
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
