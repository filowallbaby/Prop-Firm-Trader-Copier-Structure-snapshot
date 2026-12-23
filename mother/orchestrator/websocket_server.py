"""Server WebSocket a cui si collegano le VPS figlie.
Autentica le connessioni con i token, invia i segnali e riceve status e risultati dei trade.
"""

import asyncio
import logging
import json
from typing import Dict, Callable, List, Optional, Set, Any
from datetime import datetime, timezone
import websockets
from websockets.asyncio.server import ServerConnection
from websockets.protocol import State

logger = logging.getLogger(__name__)


class WebSocketServer:
    """Server per le figlie, con una sola connessione attiva per ogni vps_id.
    Se arriva una nuova connessione con un vps_id già presente, quella vecchia viene chiusa.
    """

    def __init__(
        self,
        host: str,
        port: int,
        state,
        on_child_status: Callable,
        auth_tokens: Optional[List[str]] = None
    ):
        self.host = host
        self.port = port
        self.state = state
        self.on_child_status = on_child_status
        self.auth_tokens: Set[str] = set(auth_tokens) if auth_tokens else set()

        self.connections: Dict[str, ServerConnection] = {}
        self.lock = asyncio.Lock()
        self._server = None

    async def start(self) -> None:
        """Avvia il server e resta in attesa finché non viene chiuso."""
        logger.info("Starting WebSocket server")
        logger.info(f"  Host: {self.host}")
        logger.info(f"  Port: {self.port}")
        logger.info(f"  Auth tokens configured: {len(self.auth_tokens)}")

        if not self.auth_tokens:
            logger.warning("No auth_tokens configured: authentication is DISABLED, any client can connect")

        self._server = await websockets.serve(
            self._handle_connection,
            self.host,
            self.port,
            ping_interval=30,
            ping_timeout=10,
            close_timeout=5,
            max_size=10 * 1024 * 1024
        )

        logger.info(f"WebSocket server listening on ws://{self.host}:{self.port}")

        await self._server.wait_closed()

    async def _handle_connection(self, websocket: ServerConnection) -> None:
        """Autentica una figlia e ne legge i messaggi fino alla disconnessione."""
        vps_id: Optional[str] = None
        remote_addr = websocket.remote_address

        logger.info(f"New connection from {remote_addr}")

        try:
            vps_id = await self._authenticate_connection(websocket)
            if vps_id is None:
                return

            await self._register_connection(vps_id, websocket, remote_addr)
            await self._process_messages(vps_id, websocket)

        except websockets.exceptions.ConnectionClosed as e:
            logger.info(f"Connection closed for {vps_id}: {e}")
        except asyncio.TimeoutError:
            logger.warning(f"Auth timeout from {remote_addr}")
        except Exception as e:
            logger.error(f"Error handling connection: {e}", exc_info=True)
        finally:
            await self._cleanup_connection(vps_id, websocket)

    async def _authenticate_connection(
        self, websocket: ServerConnection
    ) -> Optional[str]:
        """Restituisce il vps_id se l'autenticazione riesce, altrimenti None.
        Aspetta il messaggio auth al massimo 10 secondi; senza auth_tokens accetta qualsiasi token.
        """
        auth_msg = await asyncio.wait_for(websocket.recv(), timeout=10)

        auth_str: str
        if isinstance(auth_msg, bytes):
            auth_str = auth_msg.decode('utf-8')
        else:
            auth_str = str(auth_msg)

        auth_data = json.loads(auth_str)

        if auth_data.get('type') != 'auth':
            logger.warning(f"Expected auth message, got: {auth_data.get('type')}")
            await websocket.close(1008, "Expected auth message")
            return None

        payload = auth_data.get('payload', {})
        vps_id = payload.get('vps_id')
        token = payload.get('token', '')

        if not vps_id:
            logger.warning("Auth failed: missing vps_id")
            await self._send_auth_failed(websocket, "Missing vps_id")
            return None

        if self.auth_tokens and token not in self.auth_tokens:
            logger.warning(f"Auth failed for {vps_id}: invalid token")
            await self._send_auth_failed(websocket, "Invalid token")
            return None

        return vps_id

    async def _register_connection(
        self, vps_id: str, websocket: ServerConnection, remote_addr: Any
    ) -> None:
        """Salva la connessione autenticata e risponde con auth_ok."""
        async with self.lock:
            if vps_id in self.connections:
                try:
                    old_ws = self.connections[vps_id]
                    await old_ws.close(1000, "Replaced by new connection")
                    logger.info(f"Closed old connection for {vps_id}")
                except Exception:
                    pass

            self.connections[vps_id] = websocket

        self.state.register_vps(vps_id, remote_addr[0] if remote_addr else "")

        logger.info(f"[CONNECTED] VPS: {vps_id} from {remote_addr}")

        await websocket.send(json.dumps({
            "type": "auth_ok",
            "payload": {
                "message": "Connected successfully",
                "server_time": datetime.now(timezone.utc).isoformat()
            },
            "timestamp": datetime.now(timezone.utc).isoformat()
        }))

    async def _process_messages(self, vps_id: str, websocket: ServerConnection) -> None:
        """Legge i messaggi della figlia finché la connessione resta aperta."""
        async for message in websocket:
            message_str: str
            if isinstance(message, bytes):
                message_str = message.decode('utf-8')
            else:
                message_str = str(message)
            self._handle_message(vps_id, message_str)

    async def _cleanup_connection(
        self, vps_id: Optional[str], websocket: ServerConnection
    ) -> None:
        """Rimuove la connessione dall'elenco e segna la VPS offline.
        Non fa nulla se nel frattempo la figlia si è ricollegata con una connessione nuova.
        """
        if not vps_id:
            return

        async with self.lock:
            if self.connections.get(vps_id) is not websocket:
                return
            del self.connections[vps_id]
            self.state.set_vps_offline(vps_id)

        logger.info(f"[DISCONNECTED] VPS: {vps_id}")

    async def _send_auth_failed(self, websocket: ServerConnection, reason: str) -> None:
        """Invia auth_failed con il motivo e chiude la connessione con codice 1008."""
        try:
            await websocket.send(json.dumps({
                "type": "auth_failed",
                "payload": {"reason": reason},
                "timestamp": datetime.now(timezone.utc).isoformat()
            }))
            await websocket.close(1008, reason)
        except Exception:
            pass

    def _handle_message(self, vps_id: str, raw_message: str) -> None:
        """Aggiorna lo stato in base al tipo di messaggio ricevuto dalla figlia."""
        try:
            msg = json.loads(raw_message)
            msg_type = msg.get('type')
            payload = msg.get('payload', {})

            logger.debug(f"Message from {vps_id}: {msg_type}")

            if msg_type == 'status_update':
                self.on_child_status(vps_id, payload)
                self.state.update_vps_status(vps_id, payload)

            elif msg_type == 'position_update':
                self.state.update_vps_positions(vps_id, payload)

            elif msg_type == 'trade_result':
                logger.info(f"Trade result from {vps_id}: {payload}")
                self.state.record_trade_result(vps_id, payload)

            elif msg_type == 'pong':
                self.state.update_heartbeat(vps_id)

            elif msg_type == 'error':
                logger.error(f"Error from {vps_id}: {payload}")

            else:
                logger.warning(f"Unknown message type from {vps_id}: {msg_type}")

        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON from {vps_id}: {e}")
        except Exception as e:
            logger.error(f"Error handling message from {vps_id}: {e}", exc_info=True)

    def _is_connection_open(self, ws: ServerConnection) -> bool:
        return ws.state == State.OPEN

    async def broadcast_signal(self, signal: dict) -> None:
        """Invia un trade_signal a tutte le figlie connesse, in parallelo."""
        message = json.dumps({
            "type": "trade_signal",
            "payload": signal,
            "timestamp": datetime.now(timezone.utc).isoformat()
        })

        async with self.lock:
            connected_vps = list(self.connections.keys())

        if not connected_vps:
            logger.warning("[BROADCAST] No VPS connected - signal will be lost!")
            return

        logger.info(f"[BROADCAST] Sending signal to {len(connected_vps)} VPS")
        logger.info(f"  Action: {signal.get('action')}")
        logger.info(f"  Master Ticket: {signal.get('master_ticket')}")
        logger.info(f"  Symbol: {signal.get('symbol')}")

        tasks = []
        for vps_id in connected_vps:
            tasks.append(self._send_to_vps(vps_id, message))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        success_count = sum(1 for r in results if r is True)
        fail_count = len(results) - success_count

        logger.info(f"[BROADCAST] Delivered: {success_count}/{len(connected_vps)}")
        if fail_count > 0:
            logger.warning(f"[BROADCAST] Failed: {fail_count}")

    async def _send_to_vps(self, vps_id: str, message: str) -> bool:
        """Invia un messaggio già serializzato a una VPS e restituisce False se non ci riesce."""
        try:
            async with self.lock:
                ws = self.connections.get(vps_id)

            if ws and self._is_connection_open(ws):
                await ws.send(message)
                return True
            else:
                logger.warning(f"Cannot send to {vps_id}: connection not available")
                return False

        except Exception as e:
            logger.error(f"Error sending to {vps_id}: {e}")
            return False

    async def send_to_specific_vps(self, vps_id: str, message_type: str, payload: dict) -> bool:
        """Costruisce un messaggio del tipo indicato e lo invia a una sola VPS."""
        message = json.dumps({
            "type": message_type,
            "payload": payload,
            "timestamp": datetime.now(timezone.utc).isoformat()
        })
        return await self._send_to_vps(vps_id, message)

    async def broadcast_ping(self) -> None:
        """Invia un ping a tutte le figlie; il pong di risposta aggiorna il loro heartbeat."""
        message = json.dumps({
            "type": "ping",
            "payload": {},
            "timestamp": datetime.now(timezone.utc).isoformat()
        })

        async with self.lock:
            connections_copy = dict(self.connections)

        for vps_id, ws in connections_copy.items():
            try:
                if self._is_connection_open(ws):
                    await ws.send(message)
            except Exception as e:
                logger.debug(f"Ping failed for {vps_id}: {e}")

    def get_connected_vps(self) -> List[str]:
        """Restituisce i vps_id delle figlie connesse."""
        return list(self.connections.keys())

    def is_vps_connected(self, vps_id: str) -> bool:
        return vps_id in self.connections

    async def disconnect_vps(self, vps_id: str, reason: str = "Disconnected by server") -> None:
        """Chiude la connessione di una VPS e la segna offline."""
        async with self.lock:
            ws = self.connections.get(vps_id)
            if ws:
                try:
                    await ws.close(1000, reason)
                except Exception:
                    pass
                del self.connections[vps_id]

        self.state.set_vps_offline(vps_id)
        logger.info(f"Forcefully disconnected {vps_id}: {reason}")

    async def shutdown(self) -> None:
        """Chiude il server e tutte le connessioni."""
        logger.info("Shutting down WebSocket server...")

        async with self.lock:
            for _vps_id, ws in self.connections.items():
                try:
                    await ws.close(1001, "Server shutting down")
                except Exception:
                    pass
            self.connections.clear()

        if self._server:
            self._server.close()
            await self._server.wait_closed()

        logger.info("WebSocket server shut down")
