from functools import partial
from pathlib import Path

from robopilot.operations import Sources
from robopilot.session import Session
from robopilot.sim2real import inspect_sim2real


FIXTURES = Path(__file__).resolve().parent / "fixtures"


class FixtureSession(Session):
    def _tools(self, question=""):
        tools = super()._tools(question)
        if self.sim2real == FIXTURES / "sim2real.json":
            tools["inspect_sim2real"].run = partial(inspect_sim2real, self.sim2real)
        return tools


def fixture_session(client=None, *, healthy=False, **options):
    suffix = "-healthy.json" if healthy else ".json"
    options.setdefault("db", ":memory:")
    options.setdefault("source", "file")
    options.setdefault("path", FIXTURES / ("robot" + suffix))
    options.setdefault("sources", Sources(
        logs="file", log_file=FIXTURES / ("healthy.log" if healthy else "robot-demo.log"),
        telemetry="file", telemetry_file=FIXTURES / ("telemetry" + suffix)))
    options.setdefault("training", FIXTURES / "training.json")
    options.setdefault("metrics", FIXTURES / "ppo.csv")
    options.setdefault("sim2real", FIXTURES / "sim2real.json")
    return FixtureSession(client, **options)
