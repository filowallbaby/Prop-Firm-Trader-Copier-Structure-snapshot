"""Worker MT5, uno per conto, ognuno nel proprio processo.
Il modulo MetaTrader5 si collega a un solo terminale per processo; comandi e risposte passano da due Queue.
"""

import logging
from multiprocessing import Process, Queue
from typing import Dict, Optional, List, Any, Set
from dataclasses import dataclass
from enum import Enum
import signal
import threading
import time
import traceback

logger = logging.getLogger(__name__)

NOT_CONNECTED_ERROR = 'Not connected'


class CommandType(str, Enum):
    """Comandi accettati dal worker."""
    CONNECT = "connect"
    DISCONNECT = "disconnect"
    OPEN_POSITION = "open_position"
    CLOSE_POSITION = "close_position"
    MODIFY_POSITION = "modify_position"
    GET_POSITIONS = "get_positions"
    GET_ACCOUNT_INFO = "get_account_info"
    SHUTDOWN = "shutdown"


@dataclass
class WorkerCommand:
    """Comando per il worker, con un cmd_id per riconoscerne la risposta.
    expires_at è l'istante in cui il processo principale smette di aspettarla.
    """
    cmd_type: CommandType
    params: Optional[Dict] = None
    cmd_id: str = ""
    expires_at: Optional[float] = None

    def __post_init__(self) -> None:
        if self.params is None:
            self.params = {}
        if not self.cmd_id:
            import uuid
            self.cmd_id = str(uuid.uuid4())[:8]


@dataclass
class WorkerResponse:
    """Risposta del worker, con lo stesso cmd_id del comando."""
    cmd_id: str
    success: bool
    data: Any = None
    error: Optional[str] = None


def mt5_worker_process(
    account_type: str,
    login: int,
    password: str,
    server: str,
    path: str,
    symbol: str,
    command_queue: Queue,
    response_queue: Queue
) -> None:
    """Funzione eseguita nel processo worker di un conto MT5.
    Legge i comandi da command_queue, chiama MetaTrader5 e scrive l'esito su response_queue.
    """
    # Il Ctrl+C arriva anche ai worker, ma l'arresto lo gestisce il processo principale.
    signal.signal(signal.SIGINT, signal.SIG_IGN)

    import MetaTrader5 as mt5

    logging.basicConfig(
        level=logging.INFO,
        format=f'%(asctime)s | %(levelname)-8s | MT5-{account_type}-{login} | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    proc_logger = logging.getLogger(f"mt5_worker_{login}")

    connected = False
    actual_symbol: Optional[str] = None
    symbol_info_cache = None

    def find_symbol(base_symbol: str) -> Optional[str]:
        """Restituisce il nome del simbolo sul broker, provando varianti come XAUUSDm o GOLD.
        Se nessuna variante esiste lo cerca tra tutti i simboli del terminale.
        """
        if mt5.symbol_select(base_symbol, True): #type:ignore
            info = mt5.symbol_info(base_symbol) #type:ignore
            if info is not None:
                return base_symbol

        variants = [
            base_symbol,
            f"{base_symbol}.",
            f"{base_symbol}m",
            f"{base_symbol}c",
            f"{base_symbol}a",
            f"{base_symbol}.a",
            base_symbol.upper(),
            base_symbol.lower(),
        ]

        base_upper = base_symbol.upper()
        if 'XAU' in base_upper or 'GOLD' in base_upper:
            variants.extend([
                'GOLD', 'GOLD.', 'GOLDm', 'GOLDc', 'GOLD.a',
                'XAUUSD', 'XAUUSD.', 'XAUUSDm', 'XAUUSDc', 'XAUUSD.a'
            ])

        for var in variants:
            if mt5.symbol_select(var, True): #type:ignore
                info = mt5.symbol_info(var) #type:ignore
                if info is not None:
                    proc_logger.info(f"Symbol variant found: {base_symbol} -> {var}")
                    return var

        all_symbols = mt5.symbols_get() #type:ignore
        if all_symbols:
            base_clean = base_upper.replace('.', '').replace('M', '').replace('C', '')
            for sym in all_symbols:
                sym_clean = sym.name.upper().replace('.', '').replace('M', '').replace('C', '')
                if base_clean == sym_clean or base_clean in sym_clean:
                    if mt5.symbol_select(sym.name, True): #type:ignore
                        proc_logger.info(f"Symbol found via search: {base_symbol} -> {sym.name}")
                        return sym.name

        return None

    def connect() -> Dict[str, Any]:
        """Inizializza il terminale, verifica il login e trova il nome del simbolo sul broker."""
        nonlocal connected, actual_symbol, symbol_info_cache

        try:
            proc_logger.info(f"Connecting to {server}...")

            init_result = mt5.initialize( #type:ignore
                path=path,
                login=login,
                password=password,
                server=server,
                timeout=60000,
                portable=False
            )

            if not init_result:
                error = mt5.last_error() #type:ignore
                proc_logger.error(f"Init failed: {error}")
                return {'success': False, 'error': f'Init failed: {error}'}

            time.sleep(2)

            account_info = mt5.account_info() #type:ignore
            if account_info is None:
                proc_logger.error("Cannot get account info")
                mt5.shutdown() #type:ignore
                return {'success': False, 'error': 'Cannot get account info'}

            if account_info.login != login:
                proc_logger.error(f"Login mismatch: expected {login}, got {account_info.login}")
                mt5.shutdown() #type:ignore
                return {'success': False, 'error': 'Login mismatch'}

            actual_symbol = find_symbol(symbol)
            if actual_symbol is None:
                proc_logger.error(f"Symbol {symbol} not found (no variants available)")
                mt5.shutdown() #type:ignore
                return {'success': False, 'error': f'Symbol {symbol} not found'}

            symbol_info_cache = mt5.symbol_info(actual_symbol) #type:ignore
            if symbol_info_cache is None:
                proc_logger.error(f"Cannot get symbol info for {actual_symbol}")
                mt5.shutdown() #type:ignore
                return {'success': False, 'error': f'Cannot get symbol info for {actual_symbol}'}

            connected = True
            proc_logger.info(f"Connected! Balance: ${account_info.balance:.2f}")
            proc_logger.info(f"Using symbol: {actual_symbol} (requested: {symbol})")

            return {
                'success': True,
                'login': account_info.login,
                'server': account_info.server,
                'balance': account_info.balance,
                'equity': account_info.equity,
                'actual_symbol': actual_symbol
            }

        except Exception as e:
            proc_logger.error(f"Connect error: {e}")
            return {'success': False, 'error': str(e)}

    def disconnect() -> Dict[str, Any]:
        """Chiude la connessione al terminale MT5."""
        nonlocal connected, actual_symbol, symbol_info_cache
        try:
            mt5.shutdown() #type:ignore
            connected = False
            actual_symbol = None
            symbol_info_cache = None
            proc_logger.info("Disconnected")
            return {'success': True}
        except Exception as e:
            return {'success': False, 'error': str(e)}

    def open_position(direction: str, volume: float, tp: float = 0, sl: float = 0) -> Dict[str, Any]:
        """Apre una posizione a mercato, adattando il volume a minimo, massimo e passo del simbolo."""
        if not connected or actual_symbol is None:
            return {'success': False, 'error': NOT_CONNECTED_ERROR}

        try:
            sym_info = mt5.symbol_info(actual_symbol) #type:ignore
            if sym_info is None:
                return {'success': False, 'error': f'Symbol {actual_symbol} not found'}

            vol_min = sym_info.volume_min
            vol_max = sym_info.volume_max
            vol_step = sym_info.volume_step

            if volume < vol_min:
                volume = vol_min
            elif volume > vol_max:
                volume = vol_max

            if vol_step > 0:
                # 0.29 / 0.01 in float fa 28.999...: senza il + 1e-9 int() scenderebbe a 28 passi.
                steps = int(volume / vol_step + 1e-9)
                step_decimals = len(f"{vol_step:.8f}".rstrip('0').split('.')[1])
                volume = round(steps * vol_step, step_decimals)
                if volume < vol_min:
                    volume = vol_min

            tick = mt5.symbol_info_tick(actual_symbol) #type:ignore
            if tick is None:
                return {'success': False, 'error': 'Cannot get tick'}

            if direction == "long":
                order_type = mt5.ORDER_TYPE_BUY
                price = tick.ask
            else:
                order_type = mt5.ORDER_TYPE_SELL
                price = tick.bid

            filling = sym_info.filling_mode
            if filling & 1:
                fill_mode = mt5.ORDER_FILLING_FOK
            elif filling & 2:
                fill_mode = mt5.ORDER_FILLING_IOC
            else:
                fill_mode = mt5.ORDER_FILLING_RETURN

            request: Dict[str, Any] = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": actual_symbol,
                "volume": volume,
                "type": order_type,
                "price": price,
                "deviation": 20,
                "magic": 234000,
                "comment": f"copy_{account_type}",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": fill_mode,
            }

            if tp > 0:
                request['tp'] = round(tp, sym_info.digits)
            if sl > 0:
                request['sl'] = round(sl, sym_info.digits)

            proc_logger.info(f"Opening {direction} {volume} lots @ {price} on {actual_symbol}")

            result = mt5.order_send(request) #type:ignore

            if result is None:
                error = mt5.last_error() #type:ignore
                return {'success': False, 'error': f'order_send failed: {error}'}

            if result.retcode == mt5.TRADE_RETCODE_DONE:
                proc_logger.info(f"Position opened: ticket={result.order}")
                return {'success': True, 'ticket': result.order, 'volume': volume}
            else:
                return {'success': False, 'error': f'{result.retcode}: {result.comment}'}

        except Exception as e:
            proc_logger.error(f"Open error: {e}")
            return {'success': False, 'error': str(e)}

    def close_position(ticket: int) -> Dict[str, Any]:
        """Chiude la posizione con un ordine opposto dello stesso volume."""
        if not connected:
            return {'success': False, 'error': NOT_CONNECTED_ERROR}

        try:
            position = mt5.positions_get(ticket=ticket) #type:ignore
            if not position:
                return {'success': False, 'error': f'Position {ticket} not found'}

            position = position[0]
            sym_info = mt5.symbol_info(position.symbol) #type:ignore
            tick = mt5.symbol_info_tick(position.symbol) #type:ignore

            if position.type == mt5.ORDER_TYPE_BUY:
                order_type = mt5.ORDER_TYPE_SELL
                price = tick.bid
            else:
                order_type = mt5.ORDER_TYPE_BUY
                price = tick.ask

            filling = sym_info.filling_mode
            if filling & 1:
                fill_mode = mt5.ORDER_FILLING_FOK
            elif filling & 2:
                fill_mode = mt5.ORDER_FILLING_IOC
            else:
                fill_mode = mt5.ORDER_FILLING_RETURN

            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": position.symbol,
                "volume": position.volume,
                "type": order_type,
                "position": ticket,
                "price": price,
                "deviation": 20,
                "magic": 234000,
                "comment": "close_copy",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": fill_mode,
            }

            result = mt5.order_send(request) #type:ignore

            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                proc_logger.info(f"Position {ticket} closed")
                return {'success': True, 'ticket': ticket}
            else:
                error = f'{result.retcode}: {result.comment}' if result else 'order_send failed'
                return {'success': False, 'error': error}

        except Exception as e:
            proc_logger.error(f"Close error: {e}")
            return {'success': False, 'error': str(e)}

    def modify_position(ticket: int, tp: float, sl: float) -> Dict[str, Any]:
        """Imposta TP e SL della posizione (0 toglie il livello)."""
        if not connected:
            return {'success': False, 'error': NOT_CONNECTED_ERROR}

        try:
            position = mt5.positions_get(ticket=ticket) #type:ignore
            if not position:
                return {'success': False, 'error': f'Position {ticket} not found'}

            position = position[0]
            sym_info = mt5.symbol_info(position.symbol) #type:ignore

            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "symbol": position.symbol,
                "position": ticket,
                "tp": round(tp, sym_info.digits) if tp > 0 else 0,
                "sl": round(sl, sym_info.digits) if sl > 0 else 0,
                "magic": 234000,
            }

            result = mt5.order_send(request) #type:ignore

            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                proc_logger.info(f"Position {ticket} modified: TP={tp}, SL={sl}")
                return {'success': True}
            else:
                error = f'{result.retcode}: {result.comment}' if result else 'order_send failed'
                return {'success': False, 'error': error}

        except Exception as e:
            proc_logger.error(f"Modify error: {e}")
            return {'success': False, 'error': str(e)}

    def get_positions() -> Dict[str, Any]:
        """Restituisce le posizioni aperte sul simbolo in uso."""
        if not connected or actual_symbol is None:
            return {'success': False, 'error': NOT_CONNECTED_ERROR, 'positions': []}

        try:
            positions = mt5.positions_get(symbol=actual_symbol) #type:ignore
            if positions is None:
                return {'success': True, 'positions': []}

            result = []
            for pos in positions:
                result.append({
                    'ticket': pos.ticket,
                    'symbol': pos.symbol,
                    'type': 'long' if pos.type == 0 else 'short',
                    'volume': pos.volume,
                    'open_price': pos.price_open,
                    'current_price': pos.price_current,
                    'tp': pos.tp,
                    'sl': pos.sl,
                    'profit': pos.profit,
                    'swap': pos.swap,
                    'time': pos.time
                })

            return {'success': True, 'positions': result}

        except Exception as e:
            proc_logger.error(f"Get positions error: {e}")
            return {'success': False, 'error': str(e), 'positions': []}

    def get_account_info() -> Dict[str, Any]:
        """Restituisce saldo, equity e margine del conto."""
        if not connected:
            return {'success': False, 'error': NOT_CONNECTED_ERROR}

        try:
            info = mt5.account_info() #type:ignore
            if info is None:
                return {'success': False, 'error': 'Cannot get account info'}

            return {
                'success': True,
                'login': info.login,
                'server': info.server,
                'balance': info.balance,
                'equity': info.equity,
                'margin': info.margin,
                'free_margin': info.margin_free,
                'profit': info.profit,
                'currency': info.currency,
                'actual_symbol': actual_symbol
            }

        except Exception as e:
            proc_logger.error(f"Get account info error: {e}")
            return {'success': False, 'error': str(e)}

    proc_logger.info(f"Worker process started for {account_type}:{login}")

    running = True
    while running:
        try:
            try:
                cmd: WorkerCommand = command_queue.get(timeout=1.0)
            except Exception:
                continue

            result: Optional[Dict[str, Any]] = None

            if cmd.cmd_type == CommandType.CONNECT:
                result = connect()

            elif cmd.cmd_type == CommandType.DISCONNECT:
                result = disconnect()

            elif cmd.cmd_type == CommandType.OPEN_POSITION:
                params = cmd.params or {}
                if cmd.expires_at is not None and time.time() > cmd.expires_at:
                    # Il processo principale ha già registrato l'apertura come fallita:
                    # eseguirla ora lascerebbe una posizione che nessun segnale chiude.
                    proc_logger.error("Open command expired in the queue, not executed")
                    result = {'success': False, 'error': 'Open command expired before execution'}
                else:
                    result = open_position(
                        direction=str(params.get('direction', '')),
                        volume=float(params.get('volume', 0)),
                        tp=float(params.get('tp', 0)),
                        sl=float(params.get('sl', 0))
                    )

            elif cmd.cmd_type == CommandType.CLOSE_POSITION:
                params = cmd.params or {}
                result = close_position(ticket=int(params.get('ticket', 0)))

            elif cmd.cmd_type == CommandType.MODIFY_POSITION:
                params = cmd.params or {}
                result = modify_position(
                    ticket=int(params.get('ticket', 0)),
                    tp=float(params.get('tp', 0)),
                    sl=float(params.get('sl', 0))
                )

            elif cmd.cmd_type == CommandType.GET_POSITIONS:
                result = get_positions()

            elif cmd.cmd_type == CommandType.GET_ACCOUNT_INFO:
                result = get_account_info()

            elif cmd.cmd_type == CommandType.SHUTDOWN:
                proc_logger.info("Shutdown requested")
                disconnect()
                running = False
                result = {'success': True}

            if result is not None:
                response = WorkerResponse(
                    cmd_id=cmd.cmd_id,
                    success=result.get('success', False),
                    data=result,
                    error=result.get('error')
                )
                response_queue.put(response)

        except Exception as e:
            proc_logger.error(f"Worker loop error: {e}\n{traceback.format_exc()}")

    proc_logger.info("Worker process exiting")


class MT5WorkerProcess:
    """Avvia un worker MT5 e gli invia i comandi dal processo principale.
    I metodi sono bloccanti e attendono la risposta del worker.
    """

    def __init__(
        self,
        account_type: str,
        login: int,
        password: str,
        server: str,
        path: str,
        symbol: str
    ):
        self.account_type = account_type
        self.login = login
        self.password = password
        self.server = server
        self.path = path
        self.symbol = symbol
        self.actual_symbol: Optional[str] = None

        self.process: Optional[Process] = None
        self.command_queue: Optional[Queue] = None
        self.response_queue: Optional[Queue] = None
        self.connected = False

        self._command_lock = threading.Lock()
        self._timed_out_opens: Set[str] = set()

    def start(self) -> None:
        """Avvia il processo worker; se è già avviato non fa nulla."""
        if self.process is not None:
            return

        self.command_queue = Queue()
        self.response_queue = Queue()

        self.process = Process(
            target=mt5_worker_process,
            args=(
                self.account_type,
                self.login,
                self.password,
                self.server,
                self.path,
                self.symbol,
                self.command_queue,
                self.response_queue
            ),
            daemon=True
        )
        self.process.start()
        logger.info(f"[{self.account_type}:{self.login}] Worker process started (PID: {self.process.pid})")

    def stop(self) -> None:
        """Chiede al worker di chiudersi e lo termina se dopo 5 secondi è ancora attivo."""
        if self.process is None:
            return

        try:
            if self.command_queue:
                cmd = WorkerCommand(cmd_type=CommandType.SHUTDOWN)
                self.command_queue.put(cmd)

            self.process.join(timeout=5)

            if self.process.is_alive():
                logger.warning(f"[{self.account_type}:{self.login}] Force terminating worker")
                self.process.terminate()
                self.process.join(timeout=2)
        except Exception:
            pass

        self.process = None
        self.connected = False
        self.actual_symbol = None
        logger.info(f"[{self.account_type}:{self.login}] Worker process stopped")

    def _send_command(self, cmd_type: CommandType, params: Optional[Dict] = None, timeout: float = 30) -> Dict[str, Any]:
        """Invia un comando al worker e ne attende la risposta.
        Il lock impedisce a due thread di consumare l'uno la risposta dell'altro.
        """
        with self._command_lock:
            process = self.process
            if process is None or not process.is_alive():
                return {'success': False, 'error': 'Worker not running'}

            if self.command_queue is None or self.response_queue is None:
                return {'success': False, 'error': 'Queues not initialized'}

            start = time.time()
            cmd = WorkerCommand(cmd_type=cmd_type, params=params or {}, expires_at=start + timeout)
            self.command_queue.put(cmd)

            try:
                while time.time() - start < timeout:
                    try:
                        response: WorkerResponse = self.response_queue.get(timeout=0.5)
                        if response.cmd_id == cmd.cmd_id:
                            return response.data if response.data else {'success': response.success, 'error': response.error}
                        self._check_late_open(response)
                    except Exception:
                        if not process.is_alive():
                            return {'success': False, 'error': 'Worker not running'}

                if cmd_type == CommandType.OPEN_POSITION:
                    self._timed_out_opens.add(cmd.cmd_id)
                return {'success': False, 'error': 'Timeout waiting for response'}

            except Exception as e:
                return {'success': False, 'error': str(e)}

    def _check_late_open(self, response: WorkerResponse) -> None:
        """Segnala nel log una posizione aperta dopo il timeout del comando.
        Nessun mapping ne conosce il ticket, quindi va chiusa a mano.
        """
        if response.cmd_id not in self._timed_out_opens:
            return
        self._timed_out_opens.discard(response.cmd_id)
        if response.success and response.data:
            logger.error(f"[{self.account_type}:{self.login}] Position {response.data.get('ticket')} "
                         f"opened after the timeout and not tracked, close it manually")

    def connect(self) -> Dict[str, Any]:
        """Connette il conto e salva il simbolo effettivo trovato dal worker."""
        result = self._send_command(CommandType.CONNECT)
        self.connected = result.get('success', False)
        if self.connected:
            self.actual_symbol = result.get('actual_symbol', self.symbol)
        return result

    def disconnect(self) -> Dict[str, Any]:
        """Disconnette il conto senza fermare il processo worker."""
        result = self._send_command(CommandType.DISCONNECT)
        self.connected = False
        self.actual_symbol = None
        return result

    def open_position(self, direction: str, volume: float, tp: float = 0, sl: float = 0) -> Dict[str, Any]:
        """Apre una posizione long o short sul simbolo del conto."""
        return self._send_command(
            CommandType.OPEN_POSITION,
            {'direction': direction, 'volume': volume, 'tp': tp, 'sl': sl}
        )

    def close_position(self, ticket: int) -> Dict[str, Any]:
        """Chiude la posizione con il ticket indicato."""
        return self._send_command(
            CommandType.CLOSE_POSITION,
            {'ticket': ticket}
        )

    def modify_position(self, ticket: int, tp: float, sl: float) -> Dict[str, Any]:
        """Modifica TP e SL della posizione."""
        return self._send_command(
            CommandType.MODIFY_POSITION,
            {'ticket': ticket, 'tp': tp, 'sl': sl}
        )

    def get_positions(self) -> List[Dict[str, Any]]:
        """Restituisce le posizioni aperte, o una lista vuota in caso di errore."""
        result = self._send_command(CommandType.GET_POSITIONS)
        return result.get('positions', [])

    def get_account_info(self) -> Optional[Dict[str, Any]]:
        """Restituisce i dati del conto, o None se non sono disponibili."""
        result = self._send_command(CommandType.GET_ACCOUNT_INFO)
        if result.get('success'):
            return result
        return None
