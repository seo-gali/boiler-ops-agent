import asyncio
from datetime import datetime
from uuid import UUID
from contextlib import asynccontextmanager, contextmanager, suppress
from threading import BoundedSemaphore
from types import SimpleNamespace

from fastapi import APIRouter, FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Request, Response

from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from backend.app.security import Security, SecurityMiddleware, Login
from backend.app.feedback import router as feedback_router
from backend.app.observability import HttpObservability
from backend.app.agent.traces import TraceStore
from backend.app.config import Settings
from backend.app.domain.registry import EQUIPMENT, PROCESS_FLOWS, make_registry
from backend.app.domain.state import BoilerState
from backend.app.domain.analysis import loop_analysis, sensor_summary
from backend.app.domain.history import HistoryTimezoneMismatch, metadata as history_metadata, query_range as history_range
from backend.app.agent.tools import ReadTools
from backend.app.agent.service import AgentQuery, AgentFailure, query_agent
from backend.app.forecast.service import forecast
from backend.app.simulator.service import Simulator, SimulatorError, ProposalRequest, Decision
from backend.app.replay.csv_source import columns
from backend.app.streaming.consumer import consume
from backend.app.websocket.hub import Hub


@asynccontextmanager
async def lifespan(app):
    settings = Settings.load()
    registry = make_registry([tag for tag in columns(settings) if tag != settings.time_column])
    app.state.boiler = BoilerState(registry, settings)
    app.state.hub = Hub()
    from backend.app.streaming.security import kafka_options
    kafka_options("consumer", settings.brokers)
    app.state.security = Security()
    app.state.traces = TraceStore()
    app.state.simulator = Simulator(app.state.boiler, app.state.traces)
    task = asyncio.create_task(consume(settings, app.state.boiler, app.state.hub))
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


router = APIRouter()


@contextmanager
def reserve_history(slots):
    if not slots.acquire(blocking=False):
        raise HTTPException(429, "원본 조회가 많습니다. 잠시 후 다시 조회하세요.", headers={"Retry-After": "1"})
    try:
        yield
    finally:
        slots.release()


async def validation_error(request, error):
    return JSONResponse({"detail": [{"loc": item["loc"], "type": item["type"]} for item in error.errors()]}, status_code=422)


@router.post("/api/session")
async def login(credentials: Login, request: Request, response: Response):
    security = request.app.state.security
    token, principal = security.login(credentials)
    security.logout(request.scope)
    response.set_cookie(security.cookie_name, token, max_age=security.session_seconds,
                        httponly=True, secure=security.secure_cookie, samesite="strict", path="/")
    return principal


@router.get("/api/session")
async def session(request: Request):
    return request.state.principal


@router.delete("/api/session")
async def logout(request: Request, response: Response):
    request.app.state.security.logout(request.scope)
    response.delete_cookie(request.app.state.security.cookie_name, path="/")
    return {"status": "logged_out"}


@router.get("/api/health")
async def health():
    return {"status": "ok"}


@router.get("/api/metrics/http")
async def http_metrics(request: Request):
    request.app.state.security.operator(request.state.principal)
    return {"scope": "single-process; resets on restart", "routes": [
        {"method": method, "route": route, **entry, "status_counts": dict(entry["status_counts"]),
         "avg_duration_ms": entry["total_duration_ms"] / entry["count"]}
        for (method, route), entry in sorted(request.app.state.http_metrics.items())]}


@router.get("/api/registry")
async def registry(request: Request):
    return {"sensors": request.app.state.boiler.registry, "equipment": EQUIPMENT,
            "hierarchy": {"id": "boiler", "children": [item["id"] for item in EQUIPMENT] + ["main-steam", "generation", "unmapped"]},
            "flows": PROCESS_FLOWS,
            "position_basis": "Logical scene coordinates; not physical instrument positions"}


@router.get("/api/state")
async def state(request: Request):
    return request.app.state.boiler.snapshot()


@router.get("/api/sensors/history")
async def history(request: Request, tag: str, limit: int = Query(120, ge=1, le=3600)):
    boiler = request.app.state.boiler
    if tag not in boiler.registry:
        raise HTTPException(404, "Unknown sensor tag")
    return {"tag": tag, "unit": boiler.registry[tag]["unit"], "points": [
        {"sequence": event["sequence"], "source_time": event["source_time"], **event["sensors"][tag]}
        for event in list(boiler.history)[-limit:]]}


@router.get("/api/analysis/loop")
async def analysis_loop(request: Request, name: str = "reheater", limit: int = Query(120, ge=1, le=3600)):
    try:
        return loop_analysis(request.app.state.boiler, name, limit)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/api/history/metadata")
def source_history_metadata(request: Request):
    try:
        with reserve_history(request.app.state.history_slots):
            return history_metadata(request.app.state.boiler.settings)
    except (OSError, ValueError, TypeError) as error:
        raise HTTPException(503, "원본 CSV의 기간 정보를 읽을 수 없습니다. 데이터 파일과 일자 형식을 확인하세요.") from error


@router.get("/api/history/range")
def source_history_range(request: Request, tag: str, start: datetime, end: datetime, limit: int = Query(1000, ge=1, le=1000)):
    boiler = request.app.state.boiler
    if tag not in boiler.registry:
        raise HTTPException(404, "등록되지 않은 원본 센서입니다.")
    if (start.utcoffset() is None) != (end.utcoffset() is None):
        raise HTTPException(422, "시작과 종료 시각의 시간대 형식을 맞춰주세요.")
    if start > end:
        raise HTTPException(422, "종료 시각은 시작 시각보다 빠를 수 없습니다.")
    try:
        with reserve_history(request.app.state.history_slots):
            return history_range(boiler.settings, tag, boiler.registry[tag]['unit'], start, end, limit)
    except HistoryTimezoneMismatch as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise HTTPException(503, "원본 CSV를 읽을 수 없습니다. 파일과 센서·일자 형식을 확인하세요.") from error


@router.get("/api/analysis/sensor")
async def analysis_sensor(request: Request, tag: str):
    try:
        return sensor_summary(request.app.state.boiler, tag)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@router.get("/api/forecast")
async def temperature_forecast(request: Request):
    try:
        boiler = request.app.state.boiler
        snapshot = boiler.snapshot()
        observation = SimpleNamespace(current=boiler.current, registry=boiler.registry, snapshot=lambda: snapshot)
        return await run_in_threadpool(forecast, observation)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@router.get("/api/tools/{name}")
async def read_tool(request: Request, name: str, equipment: str, tag: str | None = None):
    try:
        tools = ReadTools(request.app.state.boiler, equipment, tag)
        return await run_in_threadpool(tools.call, name)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@router.post("/api/agent/query")
async def agent_query(request: AgentQuery, http: Request):
    try:
        tools = ReadTools(http.app.state.boiler, request.equipment, request.tag)
        def work():
            with http.app.state.traces.reserve():
                return query_agent(request, tools, http.state.principal, http.app.state.traces)
        return await http.app.state.security.model_work(http.state.principal, work)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except AgentFailure as error:
        raise HTTPException(503, {"trace_id": error.trace_id, "code": "agent_unavailable",
                                  "error": "AI 답변을 완료하지 못했습니다. 잠시 후 다시 조회하세요."}) from error


@router.get("/api/agent/traces/{trace_id}")
def agent_trace(trace_id: UUID, request: Request):
    return request.app.state.traces.read(trace_id, request.state.principal)


@router.get("/api/simulator")
async def simulator_state(request: Request):
    return await run_in_threadpool(request.app.state.simulator.snapshot, request.state.principal)


@router.get("/api/simulator/audit")
async def simulator_audit(request: Request, after_id: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    return await run_in_threadpool(request.app.state.simulator.audit_log, request.state.principal, after_id, limit)


@router.post("/api/simulator/proposals")
async def simulator_propose(request: ProposalRequest, http: Request):
    try:
        return await http.app.state.security.model_work(http.state.principal, lambda: http.app.state.simulator.propose(request, http.state.principal))
    except SimulatorError as error:
        raise HTTPException(error.status, str(error)) from error
    except (ValueError, OSError, KeyError):
        return JSONResponse({"code": "simulator_unavailable",
                             "detail": "Simulator 제안을 만들지 못했습니다. 잠시 후 다시 시도하세요."}, status_code=503)


@router.post("/api/simulator/proposals/{proposal_id}/decision")
async def simulator_decide(proposal_id: UUID, decision: Decision, request: Request):
    try:
        request.app.state.security.operator(request.state.principal)
        return await run_in_threadpool(request.app.state.simulator.decide, proposal_id, decision, request.state.principal)
    except SimulatorError as error:
        raise HTTPException(error.status, str(error)) from error


@router.websocket("/api/ws")
async def websocket(ws: WebSocket):
    security = ws.app.state.security
    try:
        principal = security.websocket_open(ws.scope)
    except HTTPException:
        await ws.close(code=1008)
        return
    try:
        await ws.accept()
    except (WebSocketDisconnect, RuntimeError, OSError, asyncio.CancelledError):
        security.websocket_close(principal)
        raise
    hub = ws.app.state.hub
    queue = hub.subscribe()

    async def send():
        await ws.send_json(ws.app.state.boiler.snapshot())
        while True:
            try:
                security.principal(ws.scope)
            except HTTPException:
                await ws.close(code=1008, reason="Session expired or revoked")
                return
            try:
                message = await asyncio.wait_for(queue.get(), timeout=.5)
            except TimeoutError:
                message = ws.app.state.boiler.snapshot()
            if message.get('type') == 'overflow':
                await ws.close(code=1013, reason='Telemetry subscriber fell behind; reconnect required')
                return
            await ws.send_json(message)

    async def receive():
        while True:
            message = await ws.receive_text()
            if len(message) > 1024:
                await ws.close(code=1009)
                return
            security.rate(("ws-message", principal.user_id), 30)

    tasks = [asyncio.create_task(send()), asyncio.create_task(receive())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except HTTPException:
        with suppress(WebSocketDisconnect, RuntimeError, OSError):
            await ws.close(code=1008, reason="WebSocket message rate exceeded")
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass
    finally:
        security.websocket_close(principal)
        hub.unsubscribe(queue)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError, WebSocketDisconnect, RuntimeError, OSError, HTTPException):
                await task


def create_app():
    application = FastAPI(title="BoilerOps Agent", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    application.state.http_metrics = {}
    application.state.history_slots = BoundedSemaphore(2)
    application.add_middleware(SecurityMiddleware, owner=application)
    application.add_middleware(HttpObservability, owner=application)
    application.add_exception_handler(RequestValidationError, validation_error)
    # HTTP 관측의 평면 경로 매칭 유지
    application.router.routes.extend(router.routes)
    application.router.routes.extend(feedback_router.routes)
    return application


app = create_app()
