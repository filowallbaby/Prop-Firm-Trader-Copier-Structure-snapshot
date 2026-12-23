"""Entry point del receiver sulla VPS figlia.
Riceve i segnali dalla madre e li replica sulle coppie prop/broker.
"""

import asyncio
import logging
import multiprocessing
import signal
import sys
import os
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from config import load_config
from pair_manager import PairManager
from websocket_client import WebSocketClient
from shared.protocol import MessageValidator


def setup_logging(log_level: str = "INFO") -> None:
    """Configura il logging su console e su logs/child_AAAAMMGG.log, con la data di avvio."""
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)

    log_file = log_dir / f"child_{datetime.now().strftime('%Y%m%d')}.log"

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
    logging.getLogger('asyncio').setLevel(logging.WARNING)


logger = logging.getLogger(__name__)


class Receiver:
    """Coordina le coppie MT5 e la connessione con la madre."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.pair_manager = PairManager(config)
        self.ws_client = WebSocketClient(
            mother_url=config['mother_url'],
            vps_id=config['vps_id'],
            auth_token=config['auth_token'],
            on_signal=self._on_signal,
            on_connected=self._on_connected,
            on_disconnected=self._on_disconnected
        )
        self._lock = asyncio.Lock()
        self._shutdown_event = asyncio.Event()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._tasks: List[asyncio.Task] = []

    async def start(self) -> None:
        """Connette le coppie e resta in ascolto dei segnali finché non viene chiesto l'arresto."""
        self._loop = asyncio.get_running_loop()

        logger.info("=" * 70)
        logger.info("PROPTRADE RECEIVER STARTING")
        logger.info("=" * 70)
        logger.info("VPS ID: %s", self.config['vps_id'])
        logger.info("Mother: %s", self.config['mother_url'])
        logger.info("Pairs: %d", len(self.config['pairs']))
        logger.info("=" * 70)

        try:
            async with self._lock:
                results = await self._loop.run_in_executor(None, self.pair_manager.connect_all)

            failed = [pair_id for pair_id, connected in results.items() if not connected]
            if failed:
                logger.warning("Pairs not fully connected: %s", ', '.join(failed))

            if not self._shutdown_event.is_set():
                self._tasks = [
                    asyncio.create_task(self._run_ws_client()),
                    asyncio.create_task(self._run_status_loop())
                ]
                await self._shutdown_event.wait()

        finally:
            await self._shutdown()

    def request_shutdown(self) -> None:
        """Avvia l'arresto del receiver; viene chiamato dal signal handler.
        Se il loop non è attivo solleva KeyboardInterrupt, come il Ctrl+C predefinito.
        """
        if self._loop is None or self._loop.is_closed():
            raise KeyboardInterrupt
        self._loop.call_soon_threadsafe(self._shutdown_event.set)

    async def _run_ws_client(self) -> None:
        """Esegue il client WebSocket e lo riavvia dopo 5 secondi se termina con un'eccezione."""
        while not self._shutdown_event.is_set():
            try:
                await self.ws_client.connect_forever()
            except Exception as e:
                logger.error("WebSocket client error: %s", e, exc_info=True)
                await asyncio.sleep(5)

    async def _run_status_loop(self) -> None:
        """Invia lo status delle coppie ogni status_interval secondi, se la madre è connessa."""
        while not self._shutdown_event.is_set():
            await asyncio.sleep(self.config['status_interval'])
            if self.ws_client.connected:
                await self._send_status()

    async def _send_status(self) -> None:
        """Raccoglie lo status delle coppie e lo invia alla madre."""
        try:
            status = await asyncio.get_running_loop().run_in_executor(
                None, self.pair_manager.get_full_status
            )
            await self.ws_client.send_status(status)
        except Exception as e:
            logger.error("Error sending status: %s", e)

    @staticmethod
    def _validate_signal(payload: dict) -> Tuple[bool, Optional[str]]:
        """Valida il segnale e scarta le aperture senza direzione o con volume zero."""
        valid, error = MessageValidator.validate_trade_signal(payload)
        if valid and payload['action'] == 'open':
            if payload['direction'] not in ('long', 'short'):
                return False, "Open signal without direction"
            if payload['volume'] <= 0:
                return False, "Open signal with zero volume"
        return valid, error

    async def _on_signal(self, payload: dict) -> None:
        """Replica un segnale della madre su tutte le coppie e invia i risultati."""
        valid, error = self._validate_signal(payload)
        if not valid:
            logger.error("Invalid signal rejected: %s", error)
            await self.ws_client.send_error(f"Invalid signal: {error}")
            return

        signal_id = payload['signal_id']

        try:
            async with self._lock:
                results = await asyncio.get_running_loop().run_in_executor(
                    None, self.pair_manager.handle_signal, payload
                )
                logger.info("Signal %s handled by %d pairs", signal_id, len(results))
                await self.ws_client.send_trade_results(results)
            await self._send_status()
        except Exception as e:
            logger.error("Error executing signal %s: %s", signal_id, e, exc_info=True)
            await self.ws_client.send_error(f"Signal {signal_id} failed: {e}")

    async def _on_connected(self) -> None:
        """Invia subito lo status dopo l'autenticazione."""
        await self._send_status()

    async def _on_disconnected(self) -> None:
        """Scrive nel log che la connessione con la madre è caduta."""
        logger.warning("Not connected to mother, trade signals paused until reconnection")

    async def _shutdown(self) -> None:
        """Chiude la connessione con la madre e ferma i worker MT5.
        Attende il lock per non interrompere un segnale in esecuzione.
        """
        logger.info("Shutting down receiver...")

        self._shutdown_event.set()

        async with self._lock:
            self.ws_client.stop()

            websocket = self.ws_client.websocket
            if websocket is not None:
                try:
                    await asyncio.wait_for(websocket.close(), timeout=5)
                except Exception as e:
                    logger.debug("Error closing websocket: %s", e)

            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)

            await asyncio.get_running_loop().run_in_executor(None, self.pair_manager.disconnect_all)

        logger.info("Receiver shutdown complete")


def main() -> None:
    """Carica la configurazione (CONFIG_PATH o config.yaml) e avvia il receiver."""
    setup_logging("INFO")

    logger.info("PropTrade Receiver v1.0")

    config_path = os.environ.get('CONFIG_PATH', 'config.yaml')

    try:
        config = load_config(config_path)
    except FileNotFoundError:
        logger.warning("Configuration not found: %s", config_path)
        sample_path = Path(__file__).with_name("config.sample.yaml")
        logger.info("Please copy %s to %s and edit it", sample_path, config_path)
        sys.exit(1)
    except ValueError as e:
        logger.error("Invalid configuration: %s", e)
        sys.exit(1)

    receiver = Receiver(config)

    def signal_handler(sig, _) -> None:
        logger.info("Received signal %s", sig)
        receiver.request_shutdown()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        asyncio.run(receiver.start())
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
    except Exception as e:
        logger.error("Fatal error: %s", e, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
