"""Gestione delle coppie prop/broker su cui vengono replicati i segnali del master.
Ogni coppia ha il suo volume ratio e ogni conto MT5 gira in un processo worker separato.
"""

import logging
from typing import Dict, List, Optional, Any
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

from mt5_worker import MT5WorkerProcess

logger = logging.getLogger(__name__)


@dataclass
class PositionMapping:
    """Ticket aperti su prop e broker per una posizione del master (None se l'apertura è fallita)."""
    master_ticket: int
    prop_ticket: Optional[int] = None
    broker_ticket: Optional[int] = None


class AccountPair:
    """Coppia prop/broker, con un worker MT5 per ciascun conto.
    Il prop copia il master 1:1, il broker apre in direzione opposta
    con il volume del master moltiplicato per volume_ratio e TP/SL scambiati.
    """

    def __init__(self, pair_config: Dict[str, Any]):
        self.pair_id = pair_config['pair_id']
        self.volume_ratio = pair_config['volume_ratio']
        self.recovery_amount = pair_config['recovery_amount']
        self.challenge_amount = pair_config['challenge_amount']

        prop_cfg = pair_config['prop']
        broker_cfg = pair_config['broker']

        self.prop_worker = MT5WorkerProcess(
            account_type='prop',
            login=prop_cfg['login'],
            password=prop_cfg['password'],
            server=prop_cfg['server'],
            path=prop_cfg['path'],
            symbol=prop_cfg['symbol']
        )

        self.broker_worker = MT5WorkerProcess(
            account_type='broker',
            login=broker_cfg['login'],
            password=broker_cfg['password'],
            server=broker_cfg['server'],
            path=broker_cfg['path'],
            symbol=broker_cfg['symbol']
        )

        self.position_mapping: Dict[int, PositionMapping] = {}
        self._lock = threading.Lock()

        self.prop_connected = False
        self.broker_connected = False

        logger.info("[%s] Created with volume_ratio=%.4f", self.pair_id, self.volume_ratio)

    def connect(self) -> bool:
        """Avvia i due worker e connette prop e broker in parallelo.
        Restituisce True solo se entrambi sono connessi.
        """
        logger.info("[%s] Starting worker processes...", self.pair_id)

        self.prop_worker.start()
        self.broker_worker.start()

        results: Dict[str, Dict[str, Any]] = {}

        def connect_prop() -> tuple:
            return ('prop', self.prop_worker.connect())

        def connect_broker() -> tuple:
            return ('broker', self.broker_worker.connect())

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(connect_prop),
                executor.submit(connect_broker)
            ]

            for future in as_completed(futures):
                try:
                    account_type, result = future.result()
                    results[account_type] = result
                except Exception as e:
                    logger.error("[%s] Connection error: %s", self.pair_id, e)

        self.prop_connected = results.get('prop', {}).get('success', False)
        self.broker_connected = results.get('broker', {}).get('success', False)

        if self.prop_connected:
            prop_info = results['prop']
            actual_sym = prop_info.get('actual_symbol', self.prop_worker.symbol)
            logger.info("[%s] PROP connected: %s@%s - Balance: $%.2f - Symbol: %s",
                       self.pair_id, prop_info.get('login'), prop_info.get('server'),
                       prop_info.get('balance', 0), actual_sym)
        else:
            logger.error("[%s] PROP connection FAILED: %s",
                        self.pair_id, results.get('prop', {}).get('error'))

        if self.broker_connected:
            broker_info = results['broker']
            actual_sym = broker_info.get('actual_symbol', self.broker_worker.symbol)
            logger.info("[%s] BROKER connected: %s@%s - Balance: $%.2f - Symbol: %s",
                       self.pair_id, broker_info.get('login'), broker_info.get('server'),
                       broker_info.get('balance', 0), actual_sym)
        else:
            logger.error("[%s] BROKER connection FAILED: %s",
                        self.pair_id, results.get('broker', {}).get('error'))

        return self.prop_connected and self.broker_connected

    def disconnect(self) -> None:
        """Ferma i worker di prop e broker."""
        logger.info("[%s] Stopping worker processes...", self.pair_id)
        self.prop_worker.stop()
        self.broker_worker.stop()
        self.prop_connected = False
        self.broker_connected = False

    def handle_signal(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        """Esegue sulla coppia un segnale open, close o modify."""
        action = signal.get('action')
        master_ticket = signal.get('master_ticket')

        logger.info("[%s] Handling %s for master ticket %s",
                   self.pair_id, action, master_ticket)

        if action == 'open':
            return self._handle_open(signal)
        elif action == 'close':
            return self._handle_close(signal)
        elif action == 'modify':
            return self._handle_modify(signal)
        else:
            return {'success': False, 'error': f'Unknown action: {action}'}

    def _handle_open(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        """Apre la posizione sul prop e quella opposta sul broker.
        Ignora il segnale se per quel master ticket ha già aperto una posizione su almeno uno dei due conti.
        """
        master_ticket = signal['master_ticket']
        direction = signal['direction']
        volume = signal['volume']
        tp = signal.get('tp', 0)
        sl = signal.get('sl', 0)

        results: Dict[str, Any] = {
            'pair_id': self.pair_id,
            'action': 'open',
            'master_ticket': master_ticket,
            'volume_ratio': self.volume_ratio,
            'prop': None,
            'broker': None
        }

        # Dopo un riavvio la madre reinvia il segnale di apertura di ogni posizione ancora aperta sul master.
        with self._lock:
            existing = self.position_mapping.get(master_ticket)

        if existing is not None and (existing.prop_ticket or existing.broker_ticket):
            logger.warning("[%s] Master ticket %s already open (prop=%s, broker=%s), open signal ignored",
                           self.pair_id, master_ticket, existing.prop_ticket, existing.broker_ticket)
            results['error'] = 'Master ticket already open, signal ignored'
            return results

        prop_result: Dict[str, Any] = {'success': False, 'error': 'Not connected'}
        if self.prop_connected:
            logger.info("[%s] Opening PROP: %s %g lots", self.pair_id, direction, volume)
            prop_result = self.prop_worker.open_position(
                direction=direction,
                volume=volume,
                tp=tp,
                sl=sl
            )

            if prop_result.get('success'):
                logger.info("[%s] PROP opened: ticket=%s, %s lots",
                           self.pair_id, prop_result.get('ticket'), prop_result.get('volume'))
            else:
                logger.error("[%s] PROP open FAILED: %s", self.pair_id, prop_result.get('error'))

        results['prop'] = prop_result

        broker_result: Dict[str, Any] = {'success': False, 'error': 'Not connected'}
        if self.broker_connected:
            inverted_direction = "short" if direction == "long" else "long"

            broker_volume = volume * self.volume_ratio

            broker_tp = 0.0
            broker_sl = 0.0

            if tp > 0 and sl > 0:
                broker_tp = sl
                broker_sl = tp
            elif tp > 0:
                broker_sl = tp
            elif sl > 0:
                broker_tp = sl

            logger.info("[%s] Opening BROKER: %s %g lots before step rounding (ratio=%.4f)",
                       self.pair_id, inverted_direction, broker_volume, self.volume_ratio)
            logger.info("[%s]   Master TP/SL: %.5f/%.5f -> Broker TP/SL: %.5f/%.5f",
                       self.pair_id, tp, sl, broker_tp, broker_sl)

            broker_result = self.broker_worker.open_position(
                direction=inverted_direction,
                volume=broker_volume,
                tp=broker_tp,
                sl=broker_sl
            )

            if broker_result.get('success'):
                logger.info("[%s] BROKER opened: ticket=%s, %s lots",
                           self.pair_id, broker_result.get('ticket'), broker_result.get('volume'))
            else:
                logger.error("[%s] BROKER open FAILED: %s", self.pair_id, broker_result.get('error'))

        results['broker'] = broker_result

        with self._lock:
            self.position_mapping[master_ticket] = PositionMapping(
                master_ticket=master_ticket,
                prop_ticket=prop_result.get('ticket') if prop_result.get('success') else None,
                broker_ticket=broker_result.get('ticket') if broker_result.get('success') else None
            )

        return results

    def _handle_close(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        """Chiude le posizioni di prop e broker legate al master ticket."""
        master_ticket = signal['master_ticket']

        results: Dict[str, Any] = {
            'pair_id': self.pair_id,
            'action': 'close',
            'master_ticket': master_ticket,
            'prop': None,
            'broker': None
        }

        with self._lock:
            mapping = self.position_mapping.get(master_ticket)

        if not mapping:
            logger.warning("[%s] No mapping for master ticket %s", self.pair_id, master_ticket)
            results['error'] = 'No position mapping found'
            return results

        if mapping.prop_ticket and self.prop_connected:
            logger.info("[%s] Closing PROP ticket %s", self.pair_id, mapping.prop_ticket)
            prop_result = self.prop_worker.close_position(mapping.prop_ticket)
            results['prop'] = prop_result

            if prop_result.get('success'):
                logger.info("[%s] PROP closed", self.pair_id)
            else:
                logger.error("[%s] PROP close FAILED: %s", self.pair_id, prop_result.get('error'))

        if mapping.broker_ticket and self.broker_connected:
            logger.info("[%s] Closing BROKER ticket %s", self.pair_id, mapping.broker_ticket)
            broker_result = self.broker_worker.close_position(mapping.broker_ticket)
            results['broker'] = broker_result

            if broker_result.get('success'):
                logger.info("[%s] BROKER closed", self.pair_id)
            else:
                logger.error("[%s] BROKER close FAILED: %s", self.pair_id, broker_result.get('error'))

        with self._lock:
            if master_ticket in self.position_mapping:
                del self.position_mapping[master_ticket]

        return results

    def _handle_modify(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        """Aggiorna TP/SL: il prop li copia, il broker li riceve scambiati."""
        master_ticket = signal['master_ticket']
        tp = signal.get('tp', 0)
        sl = signal.get('sl', 0)

        results: Dict[str, Any] = {
            'pair_id': self.pair_id,
            'action': 'modify',
            'master_ticket': master_ticket,
            'prop': None,
            'broker': None
        }

        with self._lock:
            mapping = self.position_mapping.get(master_ticket)

        if not mapping:
            logger.warning("[%s] No mapping for master ticket %s", self.pair_id, master_ticket)
            results['error'] = 'No position mapping found'
            return results

        if mapping.prop_ticket and self.prop_connected:
            logger.info("[%s] Modifying PROP: TP=%.5f, SL=%.5f", self.pair_id, tp, sl)
            prop_result = self.prop_worker.modify_position(mapping.prop_ticket, tp, sl)
            results['prop'] = prop_result

        if mapping.broker_ticket and self.broker_connected:
            broker_tp = sl if sl > 0 else 0.0
            broker_sl = tp if tp > 0 else 0.0

            logger.info("[%s] Modifying BROKER: TP=%.5f, SL=%.5f", self.pair_id, broker_tp, broker_sl)
            broker_result = self.broker_worker.modify_position(mapping.broker_ticket, broker_tp, broker_sl)
            results['broker'] = broker_result

        return results

    def get_status(self) -> Dict[str, Any]:
        """Restituisce saldo, equity, posizioni e profitto di prop e broker."""
        prop_info: Optional[Dict[str, Any]] = None
        broker_info: Optional[Dict[str, Any]] = None
        prop_positions: List[Dict[str, Any]] = []
        broker_positions: List[Dict[str, Any]] = []

        if self.prop_connected:
            prop_info = self.prop_worker.get_account_info()
            prop_positions = self.prop_worker.get_positions()

        if self.broker_connected:
            broker_info = self.broker_worker.get_account_info()
            broker_positions = self.broker_worker.get_positions()

        prop_profit = sum(p.get('profit', 0) for p in prop_positions)
        broker_profit = sum(p.get('profit', 0) for p in broker_positions)

        return {
            'pair_id': self.pair_id,
            'volume_ratio': self.volume_ratio,
            'recovery_amount': self.recovery_amount,
            'challenge_amount': self.challenge_amount,
            'prop': {
                'login': self.prop_worker.login,
                'server': self.prop_worker.server,
                'symbol': self.prop_worker.symbol,
                'actual_symbol': self.prop_worker.actual_symbol or self.prop_worker.symbol,
                'connected': self.prop_connected,
                'balance': prop_info.get('balance', 0) if prop_info else 0,
                'equity': prop_info.get('equity', 0) if prop_info else 0,
                'positions': prop_positions,
                'profit': prop_profit
            },
            'broker': {
                'login': self.broker_worker.login,
                'server': self.broker_worker.server,
                'symbol': self.broker_worker.symbol,
                'actual_symbol': self.broker_worker.actual_symbol or self.broker_worker.symbol,
                'connected': self.broker_connected,
                'balance': broker_info.get('balance', 0) if broker_info else 0,
                'equity': broker_info.get('equity', 0) if broker_info else 0,
                'positions': broker_positions,
                'profit': broker_profit
            },
            'active_mappings': len(self.position_mapping)
        }


class PairManager:
    """Coppie prop/broker di questa VPS: le connette e inoltra a ognuna i segnali della madre."""

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.vps_id = config['vps_id']
        self.pairs: List[AccountPair] = []

        for pair_config in config['pairs']:
            pair = AccountPair(pair_config)
            self.pairs.append(pair)

        logger.info("PairManager created with %d pairs", len(self.pairs))

    def connect_all(self) -> Dict[str, bool]:
        """Connette le coppie una alla volta e restituisce l'esito per pair_id."""
        logger.info("Connecting %d pairs...", len(self.pairs))

        results: Dict[str, bool] = {}

        for pair in self.pairs:
            result = pair.connect()
            results[pair.pair_id] = result

        connected = sum(1 for r in results.values() if r)
        logger.info("Connected %d/%d pairs", connected, len(self.pairs))

        return results

    def disconnect_all(self) -> None:
        """Ferma i worker di tutte le coppie."""
        logger.info("Disconnecting all pairs...")
        for pair in self.pairs:
            pair.disconnect()

    def handle_signal(self, signal: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Esegue il segnale su tutte le coppie in parallelo e restituisce un risultato per coppia."""
        logger.info("Distributing signal to %d pairs", len(self.pairs))

        results: List[Dict[str, Any]] = []

        def process_pair(pair: AccountPair) -> Dict[str, Any]:
            try:
                return pair.handle_signal(signal)
            except Exception as e:
                logger.error("[%s] Error: %s", pair.pair_id, e)
                return {
                    'pair_id': pair.pair_id,
                    'success': False,
                    'error': str(e)
                }

        with ThreadPoolExecutor(max_workers=len(self.pairs)) as executor:
            futures = {executor.submit(process_pair, pair): pair for pair in self.pairs}

            for future in as_completed(futures):
                result = future.result()
                results.append(result)

        return results

    def get_full_status(self) -> Dict[str, Any]:
        """Restituisce lo status di tutte le coppie con i profitti totali."""
        pairs_status: List[Dict[str, Any]] = []
        total_prop_profit = 0.0
        total_broker_profit = 0.0

        for pair in self.pairs:
            try:
                status = pair.get_status()
                pairs_status.append(status)
                total_prop_profit += status['prop'].get('profit', 0)
                total_broker_profit += status['broker'].get('profit', 0)
            except Exception as e:
                logger.error("[%s] Error getting status: %s", pair.pair_id, e)

        return {
            'vps_id': self.vps_id,
            'pairs': pairs_status,
            'total_prop_profit': total_prop_profit,
            'total_broker_profit': total_broker_profit,
            'net_profit': total_prop_profit + total_broker_profit
        }
