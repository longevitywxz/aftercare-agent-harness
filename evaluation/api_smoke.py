"""Verify the regular FastAPI/Worker process entry points on loopback."""
import json
import os
import socket
import subprocess
import sys
import time

import httpx

from .compare_devices import ROOT, dump


def main():
    output = ROOT / "runs" / sys.argv[1]
    output.mkdir()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    local = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("HMX_")}
    env.update(HMX_MODEL_MODE="demo",
               HMX_DATABASE_URL="sqlite:///" + (output/"api.sqlite").as_posix(),
               HMX_USERNAME="isolated-smoke", HMX_PASSWORD="temporary-local-test",
               HMX_JWT_SECRET="temporary-local-smoke-secret-not-for-deployment")
    children = []
    with (output/"api.log").open("w", encoding="utf-8") as api_log, \
            (output/"worker.log").open("w", encoding="utf-8") as worker_log, \
            httpx.Client(base_url=local, trust_env=False, timeout=2) as client:
        try:
            children.append(subprocess.Popen(
                [sys.executable, "-X", "utf8", "-m", "uvicorn", "backend.main:app_factory", "--factory",
                 "--host", "127.0.0.1", "--port", str(port)],
                env=env, cwd=ROOT, stdout=api_log, stderr=subprocess.STDOUT))
            until = time.monotonic() + 35
            while True:
                assert time.monotonic() < until and children[0].poll() is None, "API did not start"
                try:
                    health = client.get("/api/health")
                    if health.status_code == 200:
                        assert health.json()["workflowVariant"] == "two"
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.2)
            children.append(subprocess.Popen(
                [sys.executable, "-X", "utf8", "-m", "backend.worker", "--serve"],
                env=env, cwd=ROOT, stdout=worker_log, stderr=subprocess.STDOUT))
            identity = client.post("/api/auth/login", json={
                "username": env["HMX_USERNAME"], "password": env["HMX_PASSWORD"],
            }).raise_for_status().json()
            client.headers["Authorization"] = "Bearer " + identity["token"]
            examples = [
                {"title": "学习机拍照闪退", "description": "打开拍照答疑后闪退返回桌面。", "deviceModel": "HM-Pad X1",
                 "softwareVersion": "3.1", "requestId": "real-api-learning"},
                {"title": "打印机无线配置失败", "description": "无线接入失败，WLAN 报告显示 TS-02。",
                 "deviceFamily": "printer", "deviceModel": "Brother HL-L2460DWXL",
                 "connectionType": "wifi", "errorCode": "TS-02", "requestId": "real-api-printer"},
            ]
            cases = []
            for example, expected in zip(examples, ["L1", "P2"]):
                response = client.post("/api/tickets", json=example)
                assert response.status_code == 202, response.text
                tid = response.json()["ticket"]["id"]
                until = time.monotonic() + 30
                while time.monotonic() < until and children[1].poll() is None:
                    detail = client.get(f"/api/tickets/{tid}").raise_for_status().json()
                    analysis = detail["analysis"]
                    if analysis["terminal"]:
                        break
                    time.sleep(0.2)
                ids = [ref["id"] for ref in analysis["sourceRefs"]]
                assert analysis["status"] == "COMPLETED" and expected in ids, analysis
                cases.append({"deviceFamily": detail["ticket"]["deviceFamily"], "terminal": analysis["status"],
                              "sourceIds": ids, "roles": [step["id"] for step in analysis["agents"]]})
            dump(output/"result.json", {"status": "pass", "cases": cases, "upstream_model_requests": 0})
            print(json.dumps(cases, ensure_ascii=False))
        finally:
            for child in reversed(children):
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)


if __name__ == "__main__":
    main()
