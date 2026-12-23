"""Monitoraggio delle posizioni del conto master su MT5."""

import asyncio
import logging
from typing import Callable, Dict, Set, Optional, List
import time
import MetaTrader5 as mt5

logger = logging.getLogger(__name__)


class MT5Monitor:
    """Controlla a intervalli regolari le posizioni del master sul simbolo configurato.
    Chiama la callback giusta quando una posizione si apre, si chiude o cambia TP/SL.
    """

    def __init__(
        self,
        master_config: dict,
        on_position_open: Callable,
        on_position_close: Callable,
        on_position_modify: Callable,
        check_interval: float = 0.5,
        on_positions_update: Optional[Callable] = None
    ):
        self.config = master_config
        self.on_position_open = on_position_open
        self.on_position_close = on_position_close
        self.on_position_modify = on_position_modify
        self.on_positions_update = on_positions_update
        self.check_interval = check_interval

        self.symbol = master_config['symbol']
        self.known_positions: Dict[int, dict] = {}
        self.running = False
        self.connected = False
        self._last_error_time = 0
        self._error_count = 0

    async def start(self) -> None:
        """Si connette a MT5 e controlla le posizioni finché non viene chiamato stop().
        Dopo 5 errori di fila prova a riconnettersi; se non ci riesce, riprova dopo altri 5.
        """
        logger.info("Starting MT5 monitor")

        if not self._connect():
            raise RuntimeError("Failed to connect to MT5 master account")

        self.running = True
        logger.info(f"Monitoring symbol: {self.symbol}")
        logger.info(f"Check interval: {self.check_interval}s")

        while self.running:
            try:
                await self._check_positions()
                self._error_count = 0
                await asyncio.sleep(self.check_interval)

            except Exception as e:
                self._error_count += 1
                logger.error(f"Error in monitor loop ({self._error_count}): {e}", exc_info=True)

                if self._error_count >= 5:
                    logger.warning("Too many errors, attempting reconnection...")
                    self._reconnect()
                    self._error_count = 0

                await asyncio.sleep(1)

    def _connect(self) -> bool:
        """Inizializza MT5 sul conto master e verifica login e simbolo."""
        try:
            mt5.shutdown() #type:ignore

            logger.info("Connecting to master account...")
            logger.info(f"  Login: {self.config['login']}")
            logger.info(f"  Server: {self.config['server']}")
            logger.info(f"  Path: {self.config['path']}")

            init_result = mt5.initialize( #type:ignore
                path=self.config['path'],
                login=self.config['login'],
                password=self.config['password'],
                server=self.config['server'],
                timeout=60000,
                portable=False
            )

            if not init_result:
                error = mt5.last_error() #type:ignore
                logger.error(f"MT5 initialization failed: {error}")
                return False

            await_time = 3
            logger.info(f"Waiting {await_time}s for stable connection...")
            time.sleep(await_time)

            account_info = mt5.account_info() #type:ignore
            if account_info is None:
                logger.error("Cannot get account info")
                mt5.shutdown() #type:ignore
                return False

            if account_info.login != self.config['login']:
                logger.error(f"Login mismatch: expected {self.config['login']}, got {account_info.login}")
                mt5.shutdown() #type:ignore
                return False

            if not mt5.symbol_select(self.symbol, True): #type:ignore
                logger.warning(f"Cannot select symbol {self.symbol}")

            symbol_info = mt5.symbol_info(self.symbol) #type:ignore
            if symbol_info is None:
                logger.error(f"Symbol {self.symbol} not found")
                return False

            self.connected = True
            logger.info("Master account connected")
            logger.info(f"  Login: {account_info.login}")
            logger.info(f"  Server: {account_info.server}")
            logger.info(f"  Balance: ${account_info.balance:.2f}")
            logger.info(f"  Equity: ${account_info.equity:.2f}")
            logger.info(f"  Symbol: {self.symbol}")

            return True

        except Exception as e:
            logger.error(f"Connection error: {e}", exc_info=True)
            return False

    def _reconnect(self) -> bool:
        """Chiude la sessione MT5 e riprova a connettersi dopo 2 secondi."""
        logger.info("Attempting to reconnect...")
        mt5.shutdown() #type:ignore
        self.connected = False
        time.sleep(2)
        return self._connect()

    async def _check_positions(self) -> None:
        """Confronta le posizioni aperte con quelle note e chiama le callback sui cambiamenti.
        A ogni lettura riuscita passa l'elenco aggiornato a on_positions_update, se impostata.
        """
        if not self.connected:
            raise ConnectionError("MT5 not connected")

        positions = mt5.positions_get(symbol=self.symbol) #type:ignore

        if positions is None:
            error = mt5.last_error() #type:ignore
            if error[0] != 0:
                logger.error(f"Failed to get positions: {error}")
            return

        current_tickets: Set[int] = set()
        current_positions: List[dict] = []

        for pos in positions:
            ticket = pos.ticket
            current_tickets.add(ticket)

            pos_data = {
                'ticket': ticket,
                'symbol': pos.symbol,
                'type': pos.type,
                'volume': pos.volume,
                'price': pos.price_open,
                'current_price': pos.price_current,
                'tp': pos.tp,
                'sl': pos.sl,
                'profit': pos.profit,
                'swap': pos.swap,
                'time': pos.time,
                'magic': pos.magic,
                'comment': pos.comment
            }
            current_positions.append(pos_data)

            if ticket not in self.known_positions:
                self.known_positions[ticket] = pos_data
                logger.info("=" * 50)
                logger.info("[NEW POSITION DETECTED]")
                logger.info(f"  Ticket: {ticket}")
                logger.info(f"  Type: {'LONG' if pos.type == 0 else 'SHORT'}")
                logger.info(f"  Volume: {pos.volume}")
                logger.info(f"  Price: {pos.price_open}")
                logger.info(f"  TP: {pos.tp}, SL: {pos.sl}")
                logger.info("=" * 50)

                await self.on_position_open(pos_data)

            else:
                old = self.known_positions[ticket]
                tp_changed = abs(old['tp'] - pos_data['tp']) > 0.00001
                sl_changed = abs(old['sl'] - pos_data['sl']) > 0.00001

                if tp_changed or sl_changed:
                    logger.info(f"[TP/SL MODIFIED] Ticket {ticket}")
                    logger.info(f"  Old: TP={old['tp']}, SL={old['sl']}")
                    logger.info(f"  New: TP={pos_data['tp']}, SL={pos_data['sl']}")

                    self.known_positions[ticket] = pos_data
                    await self.on_position_modify(pos_data)

        # Le posizioni note che non compaiono più nella lettura sono state chiuse
        closed_tickets = set(self.known_positions.keys()) - current_tickets
        for ticket in closed_tickets:
            logger.info("=" * 50)
            logger.info(f"[POSITION CLOSED] Ticket: {ticket}")
            logger.info("=" * 50)

            del self.known_positions[ticket]
            await self.on_position_close(ticket)

        if self.on_positions_update:
            self.on_positions_update(current_positions)

    def get_current_positions(self) -> List[dict]:
        """Restituisce le posizioni note, con i dati salvati all'apertura o all'ultima modifica."""
        return list(self.known_positions.values())

    def get_account_info(self) -> Optional[dict]:
        """Restituisce saldo, equity e margine del conto master, o None se non è connesso."""
        if not self.connected:
            return None

        try:
            info = mt5.account_info() #type:ignore
            if info:
                return {
                    'login': info.login,
                    'server': info.server,
                    'balance': info.balance,
                    'equity': info.equity,
                    'margin': info.margin,
                    'free_margin': info.margin_free,
                    'profit': info.profit,
                    'currency': info.currency
                }
        except Exception as e:
            logger.error(f"Error getting account info: {e}")

        return None

    def stop(self) -> None:
        """Ferma il ciclo di controllo e chiude la connessione a MT5."""
        logger.info("Stopping MT5 monitor...")
        self.running = False
        mt5.shutdown() #type:ignore
        self.connected = False
        logger.info("MT5 monitor stopped")
