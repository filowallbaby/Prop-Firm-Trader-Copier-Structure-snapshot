"""Stato in memoria della madre, condiviso tra server WebSocket, monitor e REST API."""

import logging
from typing import Dict, List, Optional
from datetime import datetime, timezone
from dataclasses import dataclass, field
from threading import RLock

logger = logging.getLogger(__name__)


@dataclass
class VPSState:
    """Ultimo stato noto di una VPS figlia."""
    vps_id: str
    hostname: str = ""
    online: bool = False
    last_heartbeat: Optional[datetime] = None
    pairs: List[dict] = field(default_factory=list)
    total_prop_profit: float = 0.0
    total_broker_profit: float = 0.0


@dataclass
class ActiveSignal:
    """Segnale attivo (posizione aperta sul master)."""
    signal_id: str
    master_ticket: int
    symbol: str
    direction: str
    volume: float
    tp: float
    sl: float
    open_time: datetime


class SystemState:
    """Tiene lo stato di figlie, segnali attivi, posizioni del master e storico dei trade.
    Ogni accesso è protetto da un RLock.
    """

    def __init__(self):
        self._lock = RLock()
        self._vps_states: Dict[str, VPSState] = {}
        self._active_signals: Dict[int, ActiveSignal] = {}
        self._trade_history: List[dict] = []
        self._master_positions: List[dict] = []

    def register_vps(self, vps_id: str, hostname: str = "") -> None:
        """Registra una VPS figlia o, se è già nota, la segna di nuovo online."""
        with self._lock:
            if vps_id not in self._vps_states:
                self._vps_states[vps_id] = VPSState(
                    vps_id=vps_id,
                    hostname=hostname,
                    online=True,
                    last_heartbeat=datetime.now(timezone.utc)
                )
                logger.info(f"VPS registered: {vps_id}")
            else:
                self._vps_states[vps_id].online = True
                self._vps_states[vps_id].last_heartbeat = datetime.now(timezone.utc)

    def set_vps_offline(self, vps_id: str) -> None:
        """Segna una VPS come offline."""
        with self._lock:
            if vps_id in self._vps_states:
                self._vps_states[vps_id].online = False
                logger.info(f"VPS offline: {vps_id}")

    def update_vps_status(self, vps_id: str, status: dict) -> None:
        """Salva coppie e profitti inviati da una figlia, registrandola se non è ancora nota."""
        with self._lock:
            if vps_id not in self._vps_states:
                self._vps_states[vps_id] = VPSState(vps_id=vps_id)

            vps = self._vps_states[vps_id]
            vps.online = True
            vps.last_heartbeat = datetime.now(timezone.utc)
            vps.pairs = status.get('pairs', [])
            vps.total_prop_profit = status.get('total_prop_profit', 0)
            vps.total_broker_profit = status.get('total_broker_profit', 0)

    def update_heartbeat(self, vps_id: str) -> None:
        """Aggiorna l'orario dell'ultimo heartbeat di una VPS."""
        with self._lock:
            if vps_id in self._vps_states:
                self._vps_states[vps_id].last_heartbeat = datetime.now(timezone.utc)

    def update_vps_positions(self, vps_id: str, positions_data: dict) -> None:
        """Le posizioni arrivano già in status_update. Un position_update separato non cambia lo stato."""
        return None

    def get_all_vps_states(self) -> List[dict]:
        """Restituisce lo stato di tutte le VPS, con il profitto netto già calcolato."""
        with self._lock:
            result = []
            for vps_id, vps in self._vps_states.items():
                result.append({
                    'vps_id': vps.vps_id,
                    'hostname': vps.hostname,
                    'online': vps.online,
                    'last_heartbeat': vps.last_heartbeat.isoformat() if vps.last_heartbeat else None,
                    'pairs': vps.pairs,
                    'total_prop_profit': vps.total_prop_profit,
                    'total_broker_profit': vps.total_broker_profit,
                    'net_profit': vps.total_prop_profit + vps.total_broker_profit
                })
            return result

    def get_vps_state(self, vps_id: str) -> Optional[dict]:
        """Restituisce lo stato di una VPS, o None se non è registrata."""
        with self._lock:
            vps = self._vps_states.get(vps_id)
            if vps:
                return {
                    'vps_id': vps.vps_id,
                    'hostname': vps.hostname,
                    'online': vps.online,
                    'last_heartbeat': vps.last_heartbeat.isoformat() if vps.last_heartbeat else None,
                    'pairs': vps.pairs,
                    'total_prop_profit': vps.total_prop_profit,
                    'total_broker_profit': vps.total_broker_profit
                }
            return None

    def add_active_signal(self, signal: dict) -> None:
        """Salva il segnale di apertura, indicizzato per ticket del master."""
        with self._lock:
            master_ticket = signal['master_ticket']
            self._active_signals[master_ticket] = ActiveSignal(
                signal_id=signal['signal_id'],
                master_ticket=master_ticket,
                symbol=signal['symbol'],
                direction=signal['direction'],
                volume=signal['volume'],
                tp=signal['tp'],
                sl=signal['sl'],
                open_time=datetime.now(timezone.utc)
            )

    def remove_active_signal(self, master_ticket: int) -> None:
        """Rimuove il segnale di una posizione chiusa sul master."""
        with self._lock:
            if master_ticket in self._active_signals:
                del self._active_signals[master_ticket]

    def get_active_signals(self) -> List[dict]:
        """Restituisce i segnali attivi, con open_time in formato ISO."""
        with self._lock:
            result = []
            for ticket, sig in self._active_signals.items():
                result.append({
                    'signal_id': sig.signal_id,
                    'master_ticket': sig.master_ticket,
                    'symbol': sig.symbol,
                    'direction': sig.direction,
                    'volume': sig.volume,
                    'tp': sig.tp,
                    'sl': sig.sl,
                    'open_time': sig.open_time.isoformat()
                })
            return result

    def update_master_positions(self, positions: List[dict]) -> None:
        """Sostituisce le posizioni del master con quelle dell'ultima lettura."""
        with self._lock:
            self._master_positions = positions

    def get_master_positions(self) -> List[dict]:
        """Restituisce una copia dell'elenco delle posizioni del master."""
        with self._lock:
            return self._master_positions.copy()

    def record_trade_result(self, vps_id: str, result: dict) -> None:
        """Aggiunge un trade_result allo storico, che conserva solo gli ultimi 1000."""
        with self._lock:
            self._trade_history.append({
                'timestamp': datetime.now(timezone.utc).isoformat(),
                'vps_id': vps_id,
                'result': result
            })
            if len(self._trade_history) > 1000:
                self._trade_history = self._trade_history[-1000:]

    def get_trade_history(self, limit: int = 100) -> List[dict]:
        """Restituisce le voci più recenti dello storico, fino a limit."""
        with self._lock:
            return self._trade_history[-limit:]

    def get_dashboard_summary(self) -> dict:
        """Calcola i totali per la dashboard sommando i dati di tutte le VPS."""
        with self._lock:
            online_vps = sum(1 for v in self._vps_states.values() if v.online)
            total_vps = len(self._vps_states)

            total_prop_profit = sum(v.total_prop_profit for v in self._vps_states.values())
            total_broker_profit = sum(v.total_broker_profit for v in self._vps_states.values())

            total_prop_positions = 0
            total_broker_positions = 0
            for vps in self._vps_states.values():
                for pair in vps.pairs:
                    prop_pos = pair.get('prop', {}).get('positions', [])
                    broker_pos = pair.get('broker', {}).get('positions', [])
                    total_prop_positions += len(prop_pos)
                    total_broker_positions += len(broker_pos)

            return {
                'vps_online': online_vps,
                'vps_total': total_vps,
                'active_signals': len(self._active_signals),
                'master_positions': len(self._master_positions),
                'total_prop_positions': total_prop_positions,
                'total_broker_positions': total_broker_positions,
                'total_prop_profit': total_prop_profit,
                'total_broker_profit': total_broker_profit,
                'net_profit': total_prop_profit + total_broker_profit,
                'last_update': datetime.now(timezone.utc).isoformat()
            }
