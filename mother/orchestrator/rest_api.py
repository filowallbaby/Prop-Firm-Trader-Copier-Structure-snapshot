"""REST API e WebSocket della dashboard web.
Gli endpoint sono tutti in sola lettura.
"""

import logging
import asyncio
import json
from typing import List, Optional
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from pathlib import Path

logger = logging.getLogger(__name__)


class VPSStatusResponse(BaseModel):
    """Stato di una VPS figlia, come restituito da /api/vps."""
    vps_id: str
    hostname: str
    online: bool
    last_heartbeat: Optional[str]
    pairs: list
    total_prop_profit: float
    total_broker_profit: float
    net_profit: float


class DashboardSummary(BaseModel):
    """Totali mostrati nelle card della dashboard (/api/summary)."""
    vps_online: int
    vps_total: int
    active_signals: int
    master_positions: int
    total_prop_positions: int
    total_broker_positions: int
    total_prop_profit: float
    total_broker_profit: float
    net_profit: float
    last_update: str


class SignalResponse(BaseModel):
    """Segnale di apertura di una posizione del master non ancora chiusa, esposto da /api/signals."""
    signal_id: str
    master_ticket: int
    symbol: str
    direction: str
    volume: float
    tp: float
    sl: float
    open_time: str


def _setup_cors(app: FastAPI) -> None:
    """Abilita CORS per qualsiasi origine."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def _setup_rest_endpoints(app: FastAPI, state, ws_server) -> None:
    """Registra gli endpoint REST sull'app."""

    @app.get("/")
    async def root():
        """Restituisce lo stato del servizio, utile come health check."""
        return {"status": "online", "service": "PropTrade Orchestrator"}

    @app.get("/api/summary", response_model=DashboardSummary)
    async def get_summary():
        """Restituisce il riepilogo usato dalla dashboard."""
        return state.get_dashboard_summary()

    @app.get("/api/vps", response_model=List[VPSStatusResponse])
    async def get_all_vps():
        """Elenca tutte le figlie registrate, anche quelle offline."""
        return state.get_all_vps_states()

    @app.get("/api/vps/{vps_id}")
    async def get_vps(vps_id: str):
        """Restituisce lo stato di una figlia, 404 se non è registrata."""
        vps_state = state.get_vps_state(vps_id)
        if not vps_state:
            raise HTTPException(status_code=404, detail="VPS not found")
        return vps_state

    @app.get("/api/signals", response_model=List[SignalResponse])
    async def get_active_signals():
        """Elenca i segnali delle posizioni ancora aperte sul master."""
        return state.get_active_signals()

    @app.get("/api/master/positions")
    async def get_master_positions():
        """Restituisce le posizioni del master lette nell'ultimo controllo."""
        return state.get_master_positions()

    @app.get("/api/history")
    async def get_trade_history(limit: int = Query(100, ge=1)):
        """Restituisce gli ultimi trade_result ricevuti dalle figlie."""
        return state.get_trade_history(limit)

    @app.get("/api/connected")
    async def get_connected_vps():
        """Elenca i vps_id delle figlie connesse in questo momento."""
        return {"connected": ws_server.get_connected_vps()}


async def _handle_dashboard_websocket(
    websocket: WebSocket,
    state,
    dashboard_connections: List[WebSocket]
) -> None:
    """Gestisce la connessione di una dashboard.
    Dopo lo stato iniziale manda un aggiornamento a ogni refresh o dopo 30 secondi senza messaggi.
    """
    await websocket.accept()
    dashboard_connections.append(websocket)
    logger.info(f"Dashboard connected. Total: {len(dashboard_connections)}")

    try:
        await websocket.send_json({
            "type": "init",
            "data": {
                "summary": state.get_dashboard_summary(),
                "vps_list": state.get_all_vps_states(),
                "signals": state.get_active_signals()
            }
        })

        while True:
            try:
                data = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=30
                )

                msg = json.loads(data)
                if msg.get('type') == 'refresh':
                    await websocket.send_json({
                        "type": "update",
                        "data": {
                            "summary": state.get_dashboard_summary(),
                            "vps_list": state.get_all_vps_states()
                        }
                    })

            except asyncio.TimeoutError:
                await websocket.send_json({
                    "type": "update",
                    "data": {
                        "summary": state.get_dashboard_summary(),
                        "vps_list": state.get_all_vps_states()
                    }
                })

    except WebSocketDisconnect:
        logger.info("Dashboard disconnected")
    except Exception as e:
        logger.error(f"Dashboard WebSocket error: {e}")
    finally:
        if websocket in dashboard_connections:
            dashboard_connections.remove(websocket)


def _setup_dashboard_websocket(
    app: FastAPI,
    state,
    dashboard_connections: List[WebSocket]
) -> None:
    """Registra l'endpoint /ws/dashboard."""

    @app.websocket("/ws/dashboard")
    async def dashboard_websocket(websocket: WebSocket):
        await _handle_dashboard_websocket(websocket, state, dashboard_connections)


def _setup_static_files(app: FastAPI) -> None:
    """Serve il frontend su /static e la pagina su /dashboard, se la cartella esiste."""
    frontend_path = Path(__file__).parent.parent.parent / "dashboard" / "frontend"
    if frontend_path.exists():
        app.mount("/static", StaticFiles(directory=str(frontend_path)), name="static")

        @app.get("/dashboard")
        async def serve_dashboard():
            """Restituisce la pagina index.html della dashboard."""
            return FileResponse(str(frontend_path / "index.html"))


def create_api(state, ws_server) -> FastAPI:
    """Crea l'app FastAPI.
    La funzione che invia eventi alle dashboard viene salvata in app.state.broadcast_to_dashboards.
    """

    app = FastAPI(
        title="PropTrade Orchestrator API",
        description="API per il sistema di copy trading multi-VPS",
        version="1.0.0"
    )

    _setup_cors(app)

    dashboard_connections: List[WebSocket] = []

    _setup_rest_endpoints(app, state, ws_server)
    _setup_dashboard_websocket(app, state, dashboard_connections)
    _setup_static_files(app)

    async def broadcast_to_dashboards(event_type: str, data: dict) -> None:
        """Invia un evento a tutte le dashboard connesse e toglie quelle su cui l'invio fallisce."""
        if not dashboard_connections:
            return

        message = json.dumps({"type": event_type, "data": data})

        disconnected = []
        for ws in list(dashboard_connections):
            try:
                await ws.send_text(message)
            except Exception:
                disconnected.append(ws)

        for ws in disconnected:
            if ws in dashboard_connections:
                dashboard_connections.remove(ws)

    app.state.broadcast_to_dashboards = broadcast_to_dashboards

    return app
