"""Modelli per conti, coppie MT5, segnali e posizioni.
La figlia usa le classi di configurazione per leggere le coppie dal file YAML.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional
from datetime import datetime, timezone
from enum import Enum


class SignalAction(str, Enum):
    """Azione richiesta da un segnale: apertura, chiusura o modifica di TP/SL."""
    OPEN = "open"
    CLOSE = "close"
    MODIFY = "modify"


class Direction(str, Enum):
    """Direzione di una posizione, long o short."""
    LONG = "long"
    SHORT = "short"


class AccountType(str, Enum):
    """Ruolo di un conto: master, prop o broker."""
    MASTER = "master"
    PROP = "prop"
    BROKER = "broker"


@dataclass
class SymbolMapping:
    """Nomi con cui un simbolo del master compare sui diversi broker."""
    master_symbol: str
    aliases: Dict[str, str] = field(default_factory=dict)

    def get_symbol_for_broker(self, broker_name: str) -> str:
        """Restituisce il simbolo sul broker indicato, o quello del master se non c'è un alias."""
        return self.aliases.get(broker_name, self.master_symbol)

    def add_alias(self, broker_name: str, symbol: str) -> None:
        self.aliases[broker_name] = symbol


@dataclass
class SymbolConfig:
    """Limiti di volume e precisione di un simbolo su un conto."""
    symbol: str
    volume_min: float = 0.01
    volume_max: float = 100.0
    volume_step: float = 0.01
    digits: int = 5
    point: float = 0.00001

    def normalize_volume(self, volume: float) -> float:
        """Riporta il volume tra minimo e massimo e lo arrotonda per difetto al passo del simbolo."""
        if volume < self.volume_min:
            return self.volume_min
        if volume > self.volume_max:
            return self.volume_max

        if self.volume_step > 0:
            # 1e-9 compensa l'errore dei float: 0.29 / 0.01 fa 28.999..., che int() porterebbe a 28.
            steps = int(volume / self.volume_step + 1e-9)
            normalized = steps * self.volume_step
            if normalized < self.volume_min:
                normalized = self.volume_min

            decimals = len(f"{self.volume_step:.8f}".rstrip('0').split('.')[1])
            return round(normalized, decimals)

        return round(volume, 2)


@dataclass
class TradeSignal:
    """Segnale di apertura, chiusura o modifica inviato dalla madre alle figlie."""
    signal_id: str
    action: SignalAction
    master_ticket: int
    symbol: str
    direction: Direction
    volume: float
    tp: float
    sl: float
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict:
        """Restituisce il segnale come dizionario, con action e direction come stringhe."""
        return {
            'signal_id': self.signal_id,
            'action': self.action.value if isinstance(self.action, SignalAction) else self.action,
            'master_ticket': self.master_ticket,
            'symbol': self.symbol,
            'direction': self.direction.value if isinstance(self.direction, Direction) else self.direction,
            'volume': self.volume,
            'tp': self.tp,
            'sl': self.sl,
            'timestamp': self.timestamp
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'TradeSignal':
        """Ricostruisce il segnale da un dizionario; se manca il timestamp usa l'ora corrente."""
        return cls(
            signal_id=data['signal_id'],
            action=SignalAction(data['action']) if isinstance(data['action'], str) else data['action'],
            master_ticket=data['master_ticket'],
            symbol=data['symbol'],
            direction=Direction(data['direction']) if isinstance(data['direction'], str) else data['direction'],
            volume=data['volume'],
            tp=data['tp'],
            sl=data['sl'],
            timestamp=data.get('timestamp', datetime.now(timezone.utc).isoformat())
        )


@dataclass
class Position:
    """Posizione aperta su un conto MT5."""
    ticket: int
    symbol: str
    direction: str
    volume: float
    open_price: float
    current_price: float
    tp: float
    sl: float
    profit: float
    swap: float = 0.0
    open_time: int = 0
    comment: str = ""

    def to_dict(self) -> dict:
        return {
            'ticket': self.ticket,
            'symbol': self.symbol,
            'direction': self.direction,
            'volume': self.volume,
            'open_price': self.open_price,
            'current_price': self.current_price,
            'tp': self.tp,
            'sl': self.sl,
            'profit': self.profit,
            'swap': self.swap,
            'open_time': self.open_time,
            'comment': self.comment
        }


@dataclass
class AccountInfo:
    """Saldo, equity e margine di un conto MT5."""
    login: int
    server: str
    balance: float
    equity: float
    margin: float
    free_margin: float
    profit: float
    currency: str = "USD"

    def to_dict(self) -> dict:
        return {
            'login': self.login,
            'server': self.server,
            'balance': self.balance,
            'equity': self.equity,
            'margin': self.margin,
            'free_margin': self.free_margin,
            'profit': self.profit,
            'currency': self.currency
        }


@dataclass
class MasterAccountConfig:
    """Dati di accesso al conto master e simbolo da copiare."""
    login: int
    password: str
    server: str
    path: str
    symbol: str


@dataclass
class PairAccountConfig:
    """Dati di accesso e simbolo di uno dei due conti di una coppia."""
    login: int
    password: str
    server: str
    path: str
    symbol: str
    broker_name: str = ""


@dataclass
class TradingPairConfig:
    """Configurazione di una coppia prop/broker."""
    pair_id: str
    prop: PairAccountConfig
    broker: PairAccountConfig

    @classmethod
    def from_dict(cls, data: dict) -> 'TradingPairConfig':
        """Crea la coppia dalle chiavi prop_* e broker_* del config della figlia.
        Se manca prop_broker_name o broker_broker_name, come nome del broker usa la parte del server prima del trattino (Broker per Broker-Server).
        """
        return cls(
            pair_id=data['pair_id'],
            prop=PairAccountConfig(
                login=data['prop_login'],
                password=data['prop_password'],
                server=data['prop_server'],
                path=data['prop_path'],
                symbol=data['prop_symbol'],
                broker_name=data.get('prop_broker_name', data['prop_server'].split('-')[0])
            ),
            broker=PairAccountConfig(
                login=data['broker_login'],
                password=data['broker_password'],
                server=data['broker_server'],
                path=data['broker_path'],
                symbol=data['broker_symbol'],
                broker_name=data.get('broker_broker_name', data['broker_server'].split('-')[0])
            )
        )


@dataclass
class VolumeRatioConfig:
    """Importi di recovery e challenge da cui si ricava il volume ratio del broker."""
    recovery_amount: float
    challenge_amount: float

    @property
    def ratio(self) -> float:
        """Restituisce il moltiplicatore del volume del broker, (recovery_amount * 10) / challenge_amount."""
        return (self.recovery_amount * 10) / self.challenge_amount


@dataclass
class PairStatus:
    """Connessione, saldi e posizioni dei due conti di una coppia."""
    pair_id: str
    prop_login: int
    prop_server: str
    prop_connected: bool
    prop_balance: float
    prop_equity: float
    prop_positions: List[dict]
    broker_login: int
    broker_server: str
    broker_connected: bool
    broker_balance: float
    broker_equity: float
    broker_positions: List[dict]

    def to_dict(self) -> dict:
        """Raggruppa i dati dei due conti sotto le chiavi prop e broker."""
        return {
            'pair_id': self.pair_id,
            'prop': {
                'login': self.prop_login,
                'server': self.prop_server,
                'connected': self.prop_connected,
                'balance': self.prop_balance,
                'equity': self.prop_equity,
                'positions': self.prop_positions
            },
            'broker': {
                'login': self.broker_login,
                'server': self.broker_server,
                'connected': self.broker_connected,
                'balance': self.broker_balance,
                'equity': self.broker_equity,
                'positions': self.broker_positions
            }
        }


@dataclass
class VPSStatus:
    """Stato di una VPS figlia con tutte le sue coppie."""
    vps_id: str
    hostname: str
    online: bool
    last_heartbeat: str
    pairs: List[PairStatus]
    total_prop_profit: float
    total_broker_profit: float

    @property
    def net_profit(self) -> float:
        """Restituisce la somma dei profitti di prop e broker."""
        return self.total_prop_profit + self.total_broker_profit

    def to_dict(self) -> dict:
        """Restituisce lo stato come dizionario, compreso net_profit che non è un campo della dataclass."""
        return {
            'vps_id': self.vps_id,
            'hostname': self.hostname,
            'online': self.online,
            'last_heartbeat': self.last_heartbeat,
            'pairs': [p.to_dict() if hasattr(p, 'to_dict') else p for p in self.pairs],
            'total_prop_profit': self.total_prop_profit,
            'total_broker_profit': self.total_broker_profit,
            'net_profit': self.net_profit
        }


@dataclass
class TradeResult:
    """Esito di un ordine: il ticket se è andato a buon fine, altrimenti l'errore."""
    success: bool
    ticket: Optional[int] = None
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            'success': self.success,
            'ticket': self.ticket,
            'error': self.error
        }
