"""Formato dei messaggi WebSocket scambiati tra madre e figlie.
Ogni messaggio è un oggetto JSON con type, payload e timestamp.
"""

import json
from enum import Enum
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
import uuid


class MessageType(str, Enum):
    """Valori ammessi nel campo type."""

    # Dalla madre alla figlia
    AUTH_OK = "auth_ok"
    AUTH_FAILED = "auth_failed"
    TRADE_SIGNAL = "trade_signal"
    PING = "ping"

    # Dalla figlia alla madre
    AUTH = "auth"
    STATUS_UPDATE = "status_update"
    TRADE_RESULT = "trade_result"
    PONG = "pong"
    ERROR = "error"

    # Previsti ma non ancora usati
    POSITION_UPDATE = "position_update"
    CONFIG_UPDATE = "config_update"
    HEARTBEAT = "heartbeat"


@dataclass
class WebSocketMessage:
    """Messaggio scambiato tra madre e figlie."""
    type: MessageType
    payload: Dict[str, Any]
    timestamp: Optional[str] = None
    message_id: Optional[str] = None

    def __post_init__(self) -> None:
        """Imposta il timestamp UTC e un message_id di 8 caratteri se non sono stati passati."""
        if self.timestamp is None:
            self.timestamp = datetime.now(timezone.utc).isoformat()
        if self.message_id is None:
            self.message_id = str(uuid.uuid4())[:8]

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    def to_dict(self) -> dict:
        """Restituisce il messaggio come dizionario, con type già convertito in stringa."""
        return {
            "type": self.type.value if isinstance(self.type, MessageType) else self.type,
            "payload": self.payload,
            "timestamp": self.timestamp,
            "message_id": self.message_id
        }

    @classmethod
    def from_json(cls, data: str) -> 'WebSocketMessage':
        """Crea il messaggio da una stringa JSON; un type sconosciuto solleva ValueError."""
        d = json.loads(data)
        return cls(
            type=MessageType(d["type"]),
            payload=d.get("payload", {}),
            timestamp=d.get("timestamp"),
            message_id=d.get("message_id")
        )

    @classmethod
    def from_dict(cls, d: dict) -> 'WebSocketMessage':
        """Come from_json, ma parte da un dizionario già decodificato."""
        return cls(
            type=MessageType(d["type"]) if isinstance(d["type"], str) else d["type"],
            payload=d.get("payload", {}),
            timestamp=d.get("timestamp"),
            message_id=d.get("message_id")
        )


class MessageFactory:
    """Metodi di comodo per costruire i messaggi più comuni."""

    @staticmethod
    def create_auth(vps_id: str, token: str) -> WebSocketMessage:
        """Crea il messaggio auth che la figlia invia appena si connette."""
        return WebSocketMessage(
            type=MessageType.AUTH,
            payload={
                "vps_id": vps_id,
                "token": token
            }
        )

    @staticmethod
    def create_auth_ok() -> WebSocketMessage:
        return WebSocketMessage(
            type=MessageType.AUTH_OK,
            payload={"message": "Connected successfully"}
        )

    @staticmethod
    def create_auth_failed(reason: str) -> WebSocketMessage:
        """Mette il motivo del rifiuto in payload.reason."""
        return WebSocketMessage(
            type=MessageType.AUTH_FAILED,
            payload={"reason": reason}
        )

    @staticmethod
    def create_trade_signal(
        signal_id: str,
        action: str,
        master_ticket: int,
        symbol: str,
        direction: str,
        volume: float,
        tp: float,
        sl: float
    ) -> WebSocketMessage:
        """Crea il trade_signal che la madre invia alle figlie."""
        return WebSocketMessage(
            type=MessageType.TRADE_SIGNAL,
            payload={
                "signal_id": signal_id,
                "action": action,
                "master_ticket": master_ticket,
                "symbol": symbol,
                "direction": direction,
                "volume": volume,
                "tp": tp,
                "sl": sl
            }
        )

    @staticmethod
    def create_status_update(status: dict) -> WebSocketMessage:
        """Usa status come payload così com'è, quindi deve già contenere la chiave pairs."""
        return WebSocketMessage(
            type=MessageType.STATUS_UPDATE,
            payload=status
        )

    @staticmethod
    def create_position_update(positions: list) -> WebSocketMessage:
        """Crea il messaggio con le posizioni aperte della figlia."""
        return WebSocketMessage(
            type=MessageType.POSITION_UPDATE,
            payload={"positions": positions}
        )

    @staticmethod
    def create_trade_result(results: list) -> WebSocketMessage:
        """Mette in payload.results gli esiti del segnale, uno per coppia."""
        return WebSocketMessage(
            type=MessageType.TRADE_RESULT,
            payload={"results": results}
        )

    @staticmethod
    def create_ping() -> WebSocketMessage:
        return WebSocketMessage(
            type=MessageType.PING,
            payload={}
        )

    @staticmethod
    def create_pong() -> WebSocketMessage:
        return WebSocketMessage(
            type=MessageType.PONG,
            payload={}
        )

    @staticmethod
    def create_error(error_message: str, details: Optional[dict] = None) -> WebSocketMessage:
        """Crea un messaggio di errore; details finisce nel payload solo se non è vuoto."""
        payload: Dict[str, Any] = {"error": error_message}
        if details:
            payload["details"] = details
        return WebSocketMessage(
            type=MessageType.ERROR,
            payload=payload
        )


class MessageValidator:
    """Controlli sui payload in arrivo; ogni metodo restituisce (valido, messaggio di errore o None)."""

    @staticmethod
    def validate_trade_signal(payload: dict) -> Tuple[bool, Optional[str]]:
        """Controlla i campi obbligatori e i valori di action, direction e volume di un trade_signal.
        Una direction vuota e il volume 0 sono ammessi perché la madre li usa nei segnali di chiusura.
        """
        required = ['signal_id', 'action', 'master_ticket', 'symbol', 'direction', 'volume']

        for field in required:
            if field not in payload:
                return False, f"Missing required field: {field}"

        if payload['action'] not in ['open', 'close', 'modify']:
            return False, f"Invalid action: {payload['action']}"

        if payload['direction'] not in ['long', 'short', '']:
            return False, f"Invalid direction: {payload['direction']}"

        if not isinstance(payload['volume'], (int, float)) or payload['volume'] < 0:
            return False, f"Invalid volume: {payload['volume']}"

        return True, None

    @staticmethod
    def validate_auth(payload: dict) -> Tuple[bool, Optional[str]]:
        """Richiede vps_id e token nel payload."""
        if 'vps_id' not in payload:
            return False, "Missing vps_id"
        if 'token' not in payload:
            return False, "Missing token"
        return True, None

    @staticmethod
    def validate_status_update(payload: dict) -> Tuple[bool, Optional[str]]:
        """Verifica solo che ci sia la chiave pairs, non il suo contenuto."""
        if 'pairs' not in payload:
            return False, "Missing pairs"
        return True, None
