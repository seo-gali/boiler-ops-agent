"""실제 HTTP 세션·화면 검사용 격리 상태."""
import os
from types import SimpleNamespace

if os.getenv("FEEDBACK_TEST_FIXTURE") != "1":
    raise RuntimeError("Explicit isolated fixture required")

from backend.app.main import create_app
from backend.app.security import Security
from backend.app.domain.registry import DEFINITIONS, make_registry
from backend.app.domain.state import BoilerState
from backend.app.websocket.hub import Hub
from backend.app.agent.traces import TraceStore
from backend.app.simulator.service import Simulator

app = create_app()
app.state.security = Security()
settings = SimpleNamespace(history_limit=120, interval_ms=250, stale_ms=2000)
app.state.boiler = BoilerState(make_registry(list(DEFINITIONS["sensors"])), settings)
app.state.hub = Hub()
app.state.traces = TraceStore()
app.state.simulator = Simulator(app.state.boiler, app.state.traces)
