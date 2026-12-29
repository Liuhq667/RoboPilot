import json
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from robopilot import knowledge
from robopilot.meter import month
from robopilot.providers import Client
from robopilot.session import Session
from tests.support import fixture_session


def measure(count, fn):
    samples = []
    for i in range(-3, count):
        start = perf_counter_ns()
        correct = fn(i)
        elapsed = (perf_counter_ns() - start) / 1000
        if not correct:
            raise AssertionError("基准用例未取得预期结果")
        if i >= 0:
            samples.append(elapsed)
    return {"n": count, "median_us": round(median(samples), 2),
            "p95_us": round(sorted(samples)[ceil(count * .95) - 1], 2)}


def bench():
    results = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = root / "project"
        project.mkdir()
        (project / "main.py").write_text("import worker0\nworker0.train()", encoding="utf8")
        for i in range(128):
            body = ("from stable_baselines3 import PPO\ndef train():\n    PPO().learn(512)\n"
                    + "".join(f"def utility{j}(n):\n    return n * {i+j}\n" for j in range(12)))
            (project / f"worker{i}.py").write_text(body, encoding="utf8")
        session = fixture_session(project_root=project)
        try:
            def turn(question, count):
                return bool(session.ask(question)) and session.last["calls"] == count and not session.last["online"]

            for name, question, calls in (("chat", "你好", 0), ("memory", "/check 只检查内存", 1),
                                          ("curve", "/check PPO 训练曲线", 1), ("robot", "/check 机器人诊断", 4)):
                results[name] = measure(60, lambda i: turn(question, calls))
            results["project"] = measure(35, lambda i: "PPO" in session.ask("/project").splitlines()[2])
            session.close()
            session = Session(Client("openai", "test", "test", "unit-test-placeholder"), db=":memory:")
            db = session.memory.db
            entry = (session.memory.scope, month(), "test", 13, 7, 0, 0, "0.000001", "0")
            with db:
                db.executemany("INSERT INTO api_usage(scope,month,model,inp,out,cached,reasoning,cost,held) "
                               "VALUES(?,?,?,?,?,?,?,?,?)", [entry] * 10000)
            results["usage"] = measure(60, lambda i: "200,000 Token" in session.ask("/usage"))
            with db:
                db.execute("INSERT INTO api_usage(scope,month,model,inp,out,cached,reasoning,cost,held) "
                           "VALUES(?,?,?,?,?,?,?,?,?)", entry)
            if session.meter.monthly().input != 130013:
                raise AssertionError("写入后月用量没有刷新")
        finally:
            session.close()
        queries = ("关节离线", "显存不足", "策略部署延迟", "训练损失", "系统内存", "CAN 总线")
        results["library"] = measure(60, lambda i: knowledge.search(queries[i % len(queries)])["结果"])
        docs = root / "knowledge"
        docs.mkdir()
        for i in range(8):
            rows = []
            for j in range(16):
                number = 16 * i + j
                content = (f"检查传感器读数，复核控制周期和总线延迟。采样中断后先排查供电及连接。通道{number}。" * 7)
                rows.append(f"## device{number}\n{content}")
            (docs / f"doc{i}.md").write_text("\n".join(rows), encoding="utf8")
        with patch.object(knowledge, "ROOT", root):
            def hit(i):
                name = f"device{i % 128}"
                hits = knowledge.search(f"{name} 传感器读数")["结果"]
                return hits and hits[0]["来源"].endswith("#" + name)
            results["library_128"] = measure(60, hit)
    return results


if __name__ == "__main__":
    print(json.dumps(bench(), sort_keys=True))
