"""Entry point dell'orchestrator sulla VPS madre.
Avvia il monitor MT5, il server WebSocket per le figlie e la REST API con la dashboard.
"""

import asyncio
import logging
import signal
import sys
import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional, Set

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

import uvicorn

from config import load_config
from mt5_monitor import MT5Monitor
from websocket_server import WebSocketServer
from state_manager import SystemState
from rest_api import create_api


def setup_logging(log_level: str = "INFO") -> None:
    """Configura il logging su console e su logs/mother_AAAAMMGG.log, con la data di avvio."""

    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)

    log_file = log_dir / f"mother_{datetime.now().strftime('%Y%m%d')}.log"

    logging.basicConfig(
        level=getattr(logging, log_level.upper()),
        format='%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S',
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding='utf-8')
        ]
    )

    logging.getLogger('websockets').setLevel(logging.WARNING)
    logging.getLogger('uvicorn').setLevel(logging.WARNING)
    logging.getLogger('asyncio').setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


class Orchestrator:
    """Coordina i componenti della madre e trasforma gli eventi del master in segnali per le figlie."""

    def __init__(self, config: dict):
        self.config = config
        self.state = SystemState()
        self.mt5_monitor: Optional[MT5Monitor] = None
        self.ws_server: Optional[WebSocketServer] = None
        self.api_app = None
        self.api_server: Optional[uvicorn.Server] = None
        self._dashboard_updates: Set[asyncio.Task] = set()
        self._shutdown_event = asyncio.Event()

    async def start(self) -> None:
        """Avvia tutti i componenti e resta in attesa finché non terminano."""
        logger.info("=" * 70)
        logger.info("PROPTRADE ORCHESTRATOR STARTING")
        logger.info("=" * 70)
        logger.info(f"VPS ID: {self.config['vps_id']}")
        logger.info(f"Master Account: {self.config['master']['login']}")
        logger.info(f"Symbol: {self.config['master']['symbol']}")
        logger.info("=" * 70)

        try:
            self.ws_server = WebSocketServer(
                host="0.0.0.0",
                port=self.config['websocket_port'],
                state=self.state,
                on_child_status=self._on_child_status,
                auth_tokens=self.config.get('auth_tokens', [])
            )

            self.api_app = create_api(self.state, self.ws_server)

            self.mt5_monitor = MT5Monitor(
                master_config=self.config['master'],
                on_position_open=self._on_position_open,
                on_position_close=self._on_position_close,
                on_position_modify=self._on_position_modify,
                check_interval=self.config.get('check_interval', 0.5),
                on_positions_update=self.state.update_master_positions
            )

            await asyncio.gather(
                self._run_ws_server(),
                self._run_api_server(),
                self._run_mt5_monitor(),
                self._run_heartbeat(),
                return_exceptions=True
            )

        except Exception as e:
            logger.error(f"Fatal error: {e}", exc_info=True)
            raise

    async def _run_ws_server(self) -> None:
        try:
            if self.ws_server:
                await self.ws_server.start()
        except Exception as e:
            logger.error(f"WebSocket server error: {e}", exc_info=True)

    async def _run_api_server(self) -> None:
        """Avvia uvicorn con la REST API sulla porta api_port."""
        if self.api_app is None:
            logger.error("API app not initialized")
            return

        config = uvicorn.Config(
            app=self.api_app,
            host="0.0.0.0",
            port=self.config['api_port'],
            log_level="warning"
        )
        self.api_server = uvicorn.Server(config)

        logger.info(f"REST API starting on http://0.0.0.0:{self.config['api_port']}")

        try:
            await self.api_server.serve()
        except Exception as e:
            logger.error(f"API server error: {e}", exc_info=True)

    async def _run_mt5_monitor(self) -> None:
        try:
            if self.mt5_monitor:
                await self.mt5_monitor.start()
        except Exception as e:
            logger.error(f"MT5 monitor error: {e}", exc_info=True)

    async def _run_heartbeat(self) -> None:
        """Invia un ping alle figlie ogni 30 secondi fino all'arresto."""
        while True:
            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=30)
                return
            except asyncio.TimeoutError:
                pass

            try:
                if self.ws_server:
                    await self.ws_server.broadcast_ping()
            except Exception as e:
                logger.debug(f"Heartbeat error: {e}")

    def _on_child_status(self, vps_id: str, status: dict) -> None:
        """Riceve lo status_update di una figlia e fa aggiornare le dashboard aperte."""
        logger.debug(f"Status from {vps_id}: {len(status.get('pairs', []))} pairs")
        if self.api_app is None:
            return
        task = asyncio.get_running_loop().create_task(self._push_dashboard_update())
        self._dashboard_updates.add(task)
        task.add_done_callback(self._dashboard_updates.discard)

    async def _push_dashboard_update(self) -> None:
        """Invia alle dashboard il riepilogo e lo stato aggiornato di tutte le VPS."""
        try:
            await asyncio.wait_for(
                self.api_app.state.broadcast_to_dashboards('update', {
                    'summary': self.state.get_dashboard_summary(),
                    'vps_list': self.state.get_all_vps_states()
                }),
                timeout=2
            )
        except Exception as e:
            logger.warning(f"Dashboard update failed: {e!r}")

    async def _on_position_open(self, position: dict) -> None:
        """Registra il segnale di apertura tra quelli attivi e lo invia a figlie e dashboard."""
        signal_id = f"sig_{position['ticket']}_{int(datetime.now(timezone.utc).timestamp())}"

        direction = "long" if position['type'] == 0 else "short"

        signal = {
            'signal_id': signal_id,
            'action': 'open',
            'master_ticket': position['ticket'],
            'symbol': position['symbol'],
            'direction': direction,
            'volume': position['volume'],
            'tp': position['tp'],
            'sl': position['sl']
        }

        self.state.add_active_signal(signal)

        if self.ws_server:
            await self.ws_server.broadcast_signal(signal)
        await self._notify_dashboards(signal)

        logger.info(f"[SIGNAL SENT] OPEN - Ticket: {position['ticket']}, {direction} {position['volume']} lots")

    async def _on_position_close(self, ticket: int) -> None:
        """Toglie il segnale attivo e invia la chiusura a figlie e dashboard."""
        signal_id = f"sig_{ticket}_{int(datetime.now(timezone.utc).timestamp())}"

        signal = {
            'signal_id': signal_id,
            'action': 'close',
            'master_ticket': ticket,
            'symbol': '',
            'direction': '',
            'volume': 0,
            'tp': 0,
            'sl': 0
        }

        self.state.remove_active_signal(ticket)

        if self.ws_server:
            await self.ws_server.broadcast_signal(signal)
        await self._notify_dashboards(signal)

        logger.info(f"[SIGNAL SENT] CLOSE - Ticket: {ticket}")

    async def _on_position_modify(self, position: dict) -> None:
        """Invia a figlie e dashboard il segnale di modifica con i nuovi TP/SL."""
        signal_id = f"sig_{position['ticket']}_{int(datetime.now(timezone.utc).timestamp())}"
        direction = "long" if position['type'] == 0 else "short"

        signal = {
            'signal_id': signal_id,
            'action': 'modify',
            'master_ticket': position['ticket'],
            'symbol': position['symbol'],
            'direction': direction,
            'volume': position['volume'],
            'tp': position['tp'],
            'sl': position['sl']
        }

        if self.ws_server:
            await self.ws_server.broadcast_signal(signal)
        await self._notify_dashboards(signal)

        logger.info(f"[SIGNAL SENT] MODIFY - Ticket: {position['ticket']}, TP={position['tp']}, SL={position['sl']}")

    async def _notify_dashboards(self, signal: dict) -> None:
        """Inoltra il segnale come trade_event alle dashboard aperte.
        Dopo 2 secondi rinuncia, per non rallentare il ciclo del monitor.
        """
        if self.api_app is None:
            return
        try:
            await asyncio.wait_for(
                self.api_app.state.broadcast_to_dashboards('trade_event', signal),
                timeout=2
            )
        except Exception as e:
            logger.warning(f"Dashboard notification failed: {e!r}")

    async def shutdown(self) -> None:
        """Ferma monitor, REST API e server WebSocket."""
        logger.info("Shutting down orchestrator...")

        self._shutdown_event.set()

        if self.mt5_monitor:
            self.mt5_monitor.stop()

        if self.api_server:
            self.api_server.should_exit = True

        if self.ws_server:
            await self.ws_server.shutdown()

        logger.info("Orchestrator shutdown complete")


def main() -> None:
    """Carica la configurazione, gestisce SIGINT/SIGTERM e avvia l'orchestrator."""

    setup_logging("INFO")

    logger.info("PropTrade Orchestrator v1.0")

    config_path = os.environ.get('CONFIG_PATH', 'config.yaml')

    try:
        config = load_config(config_path)
    except FileNotFoundError:
        logger.warning(f"Configuration not found: {config_path}")
        sample_path = Path(__file__).with_name("config.sample.yaml")
        logger.info(f"Please copy {sample_path} to {config_path} and edit it")
        sys.exit(1)
    except ValueError as e:
        logger.error(f"Invalid configuration: {e}")
        sys.exit(1)

    orchestrator = Orchestrator(config)

    shutdown_task: Optional[asyncio.Task] = None

    def signal_handler(sig, _) -> None:
        nonlocal shutdown_task
        logger.info(f"Received signal {sig}")
        if shutdown_task is None:
            shutdown_task = asyncio.create_task(orchestrator.shutdown())

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        asyncio.run(orchestrator.start())
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
