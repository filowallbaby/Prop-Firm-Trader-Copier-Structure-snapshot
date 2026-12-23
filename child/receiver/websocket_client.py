"""Client WebSocket verso la VPS madre."""

import asyncio
import logging
import json
from typing import Callable, Optional, Awaitable
from datetime import datetime, timezone
import websockets
from websockets import ClientConnection

logger = logging.getLogger(__name__)


class WebSocketClient:
    """Tiene la connessione con la madre, riceve i segnali e invia status e risultati."""

    def __init__(
        self,
        mother_url: str,
        vps_id: str,
        auth_token: str,
        on_signal: Callable[[dict], Awaitable[None]],
        on_connected: Callable[[], Awaitable[None]],
        on_disconnected: Callable[[], Awaitable[None]]
    ):
        self.mother_url = mother_url
        self.vps_id = vps_id
        self.auth_token = auth_token
        self.on_signal = on_signal
        self.on_connected = on_connected
        self.on_disconnected = on_disconnected

        self.websocket: Optional[ClientConnection] = None
        self.connected = False
        self._reconnect_delay = 5
        self._max_reconnect_delay = 60
        self._running = True

    async def connect_forever(self) -> None:
        """Resta connesso alla madre, riprovando con un'attesa che raddoppia fino a 60 secondi.
        Quando una connessione autenticata si chiude, anche senza errori, chiama on_disconnected una volta sola.
        """
        delay = self._reconnect_delay

        while self._running:
            try:
                await self._connect()
            except (websockets.exceptions.WebSocketException,
                    asyncio.TimeoutError,
                    OSError) as e:
                logger.error("Connection error: %s", e)
            finally:
                was_connected = self.connected
                self.connected = False
                self.websocket = None
                if was_connected:
                    delay = self._reconnect_delay
                    await self.on_disconnected()

            if not self._running:
                break

            logger.info("Reconnecting in %ds...", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._max_reconnect_delay)

    async def _connect(self) -> None:
        """Apre la connessione, si autentica e gestisce i messaggi fino alla chiusura."""
        logger.info("Connecting to mother: %s", self.mother_url)

        async with websockets.connect(
            self.mother_url,
            ping_interval=30,
            ping_timeout=10,
            close_timeout=5
        ) as websocket:
            self.websocket = websocket

            auth_message = json.dumps({
                "type": "auth",
                "payload": {
                    "vps_id": self.vps_id,
                    "token": self.auth_token
                },
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
            await websocket.send(auth_message)

            response = await asyncio.wait_for(websocket.recv(), timeout=10)
            response_str = response if isinstance(response, str) else bytes(response).decode('utf-8')
            response_data = json.loads(response_str)

            if response_data.get('type') == 'auth_failed':
                reason = response_data.get('payload', {}).get('reason', 'Unknown')
                raise ConnectionError(f"Auth failed: {reason}")

            if response_data.get('type') != 'auth_ok':
                raise ConnectionError(f"Unexpected response: {response_data}")

            self.connected = True
            logger.info("Connected to mother")
            await self.on_connected()

            async for message in websocket:
                message_str = message if isinstance(message, str) else bytes(message).decode('utf-8')
                await self._handle_message(message_str)

            if self._running:
                logger.info("Connection closed by mother: %s", websocket.close_reason or websocket.close_code)

    async def _handle_message(self, raw_message: str) -> None:
        """Passa i segnali di trading a on_signal e risponde ai ping."""
        try:
            msg = json.loads(raw_message)
            msg_type = msg.get('type')
            payload = msg.get('payload', {})

            if msg_type == 'trade_signal':
                action = payload.get('action', '?')
                master_ticket = payload.get('master_ticket', '?')
                logger.info("[SIGNAL] %s - Master Ticket: %s", action.upper(), master_ticket)
                await self.on_signal(payload)

            elif msg_type == 'ping':
                await self._send_pong()

        except json.JSONDecodeError as e:
            logger.error("Invalid JSON in message: %s", e)
        except Exception as e:
            logger.error("Error handling message: %s", e)

    async def _send_pong(self) -> None:
        """Risponde al ping della madre."""
        if self.websocket and self.connected:
            try:
                await self.websocket.send(json.dumps({
                    "type": "pong",
                    "payload": {},
                    "timestamp": datetime.now(timezone.utc).isoformat()
                }))
            except websockets.exceptions.WebSocketException as e:
                logger.debug("Error sending pong: %s", e)

    async def send_status(self, status: dict) -> None:
        """Invia alla madre lo status delle coppie."""
        if not self.connected or not self.websocket:
            return

        try:
            message = json.dumps({
                "type": "status_update",
                "payload": status,
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
            await self.websocket.send(message)
        except websockets.exceptions.WebSocketException as e:
            logger.error("Error sending status: %s", e)

    async def send_trade_results(self, results: list) -> None:
        """Invia alla madre i risultati di un segnale, uno per coppia."""
        if not self.connected or not self.websocket:
            return

        try:
            message = json.dumps({
                "type": "trade_result",
                "payload": {"results": results},
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
            await self.websocket.send(message)
        except websockets.exceptions.WebSocketException as e:
            logger.error("Error sending trade results: %s", e)

    async def send_error(self, error_message: str) -> None:
        """Segnala un errore alla madre."""
        if not self.connected or not self.websocket:
            return

        try:
            message = json.dumps({
                "type": "error",
                "payload": {"error": error_message},
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
            await self.websocket.send(message)
        except websockets.exceptions.WebSocketException:
            pass

    def stop(self) -> None:
        """Ferma le riconnessioni; il WebSocket aperto va chiuso dal chiamante."""
        self._running = False
        self.connected = False
