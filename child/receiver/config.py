"""Caricamento e validazione della configurazione della VPS figlia."""

import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Set
import yaml

def _get_project_root() -> Path:
    """Trova la root del progetto cercando la cartella 'shared'."""
    current = Path(__file__).resolve().parent
    for _ in range(5):
        if (current / 'shared').is_dir():
            return current
        current = current.parent
    return Path(__file__).resolve().parent.parent

PROJECT_ROOT = _get_project_root()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shared.crypto import ConfigCrypto, DEFAULT_KEY_PATH
from shared.models import PairAccountConfig, TradingPairConfig, VolumeRatioConfig

logger = logging.getLogger(__name__)

DEFAULT_STATUS_INTERVAL = 5
ACCOUNT_FIELDS = ['login', 'password', 'server', 'path', 'symbol']
PAIR_FIELDS = ['pair_id', 'recovery_amount', 'challenge_amount'] + [
    f"{prefix}_{field}" for prefix in ('prop', 'broker') for field in ACCOUNT_FIELDS
]


def load_config(config_path: str = "config.yaml") -> dict:
    """Carica e valida la configurazione della figlia.
    Prova prima il file criptato .enc, poi quello in chiaro.
    """
    path = Path(config_path)
    encrypted_path = path.with_suffix('.enc')

    config = None

    if encrypted_path.exists():
        logger.info("Loading encrypted configuration: %s", encrypted_path)
        crypto = ConfigCrypto(key_path=str(path.with_name(DEFAULT_KEY_PATH)))
        config = crypto.decrypt_config(str(encrypted_path))

    if config is None and path.exists():
        logger.info("Loading plain configuration: %s", path)
        try:
            with open(path, 'r', encoding='utf-8') as f:
                config = yaml.safe_load(f)
        except yaml.YAMLError as e:
            # Solo la posizione: il testo di PyYAML cita la riga, che può contenere una password.
            mark = getattr(e, 'problem_mark', None)
            where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
            raise ValueError(f"Invalid YAML in {path}{where}") from e

    if config is None:
        if encrypted_path.exists():
            raise ValueError(f"Cannot decrypt {encrypted_path}, check the key file")
        if path.exists():
            raise ValueError(f"Configuration file is empty: {path}")
        raise FileNotFoundError(f"Configuration not found: {path} or {encrypted_path}")

    validated = validate_config(config)

    logger.info("Configuration loaded successfully")
    logger.info("  VPS ID: %s", validated['vps_id'])
    logger.info("  Mother URL: %s", validated['mother_url'])
    logger.info("  Pairs: %d", len(validated['pairs']))
    for pair in validated['pairs']:
        logger.info("    %s: volume_ratio=%.4f", pair['pair_id'], pair['volume_ratio'])

    return validated


def _is_positive_int(value: Any) -> bool:
    """Verifica che il valore sia un intero positivo, esclusi i bool."""
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_positive_number(value: Any) -> bool:
    """Come _is_positive_int, ma accetta anche i float."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _is_non_empty_string(value: Any) -> bool:
    """Verifica che il valore sia una stringa non vuota, spazi esclusi."""
    return isinstance(value, str) and bool(value.strip())


def _validate_pair(pair: Any, label: str, seen_ids: Set[str]) -> List[str]:
    """Restituisce gli errori trovati in una coppia.
    Registra il pair_id in seen_ids per scoprire i duplicati.
    """
    if not isinstance(pair, dict):
        return [f"{label} must be a mapping"]

    missing = [field for field in PAIR_FIELDS if field not in pair]
    if missing:
        return [f"{label}: missing field {field}" for field in missing]

    errors = []

    pair_id = pair['pair_id']
    if not _is_non_empty_string(pair_id):
        errors.append(f"{label}.pair_id must be a non-empty string")
    elif pair_id in seen_ids:
        errors.append(f"Duplicate pair_id: {pair_id}")
    else:
        seen_ids.add(pair_id)

    for field in ('recovery_amount', 'challenge_amount'):
        if not _is_positive_number(pair[field]):
            errors.append(f"{label}.{field} must be a positive number")

    for prefix in ('prop', 'broker'):
        if not _is_positive_int(pair[f"{prefix}_login"]):
            errors.append(f"{label}.{prefix}_login must be a positive integer")

        for field in ('password', 'server', 'path', 'symbol'):
            key = f"{prefix}_{field}"
            if not _is_non_empty_string(pair[key]):
                errors.append(f"{label}.{key} must be a non-empty string")

        mt5_path = pair[f"{prefix}_path"]
        if _is_non_empty_string(mt5_path) and not Path(mt5_path).exists():
            logger.warning("[%s] MT5 path does not exist: %s", label, mt5_path)

    return errors


def _find_shared_terminals(pairs: List[Dict[str, Any]]) -> List[str]:
    """Restituisce un errore per ogni conto che usa lo stesso terminale MT5 di un altro.
    Due worker sullo stesso terminal64.exe si cambiano il login a vicenda e gli ordini finiscono sul conto sbagliato.
    """
    errors: List[str] = []
    owners: Dict[str, str] = {}

    for pair in pairs:
        for prefix in ('prop', 'broker'):
            account = f"{pair['pair_id']}.{prefix}"
            mt5_path = os.path.normcase(os.path.normpath(pair[f"{prefix}_path"].strip()))
            if mt5_path in owners:
                errors.append(f"{account} uses the same MT5 terminal as {owners[mt5_path]}")
            else:
                owners[mt5_path] = account

    return errors


def _account_to_dict(account: PairAccountConfig) -> Dict[str, Any]:
    """Converte i dati di un conto nel dizionario letto da AccountPair.
    Il simbolo resta com'è scritto, tolti gli spazi ai lati: alcuni broker usano nomi come XAUUSDm o US30.cash.
    """
    return {
        'login': account.login,
        'password': account.password,
        'server': account.server,
        'path': account.path,
        'symbol': account.symbol.strip()
    }


def validate_config(config: dict) -> dict:
    """Valida la configurazione della figlia e la restituisce nel formato letto da PairManager.
    Raccoglie gli errori e li segnala insieme in un unico ValueError.
    """
    if not isinstance(config, dict):
        raise ValueError("Configuration errors: configuration must be a mapping")

    errors: List[str] = []

    required_top = ['vps_id', 'mother_url', 'auth_token', 'pairs']
    for field in required_top:
        if field not in config:
            errors.append(f"Missing required field: {field}")

    if errors:
        raise ValueError(f"Configuration errors: {', '.join(errors)}")

    if not _is_non_empty_string(config['vps_id']):
        errors.append("vps_id must be a non-empty string")

    mother_url = config['mother_url']
    if not isinstance(mother_url, str) or not mother_url.startswith(('ws://', 'wss://')):
        errors.append("mother_url must be a string starting with ws:// or wss://")

    if not isinstance(config['auth_token'], str):
        errors.append("auth_token must be a string")

    status_interval = config.get('status_interval', DEFAULT_STATUS_INTERVAL)
    if not _is_positive_number(status_interval):
        errors.append("status_interval must be a positive number of seconds")

    pairs = config['pairs']
    if not isinstance(pairs, list) or not pairs:
        errors.append("pairs must be a non-empty list")
        pairs = []

    seen_ids: Set[str] = set()
    for index, pair in enumerate(pairs, start=1):
        label = f"pairs[{index}]"
        if isinstance(pair, dict) and _is_non_empty_string(pair.get('pair_id')):
            label = pair['pair_id']
        errors.extend(_validate_pair(pair, label, seen_ids))

    if not errors:
        errors = _find_shared_terminals(pairs)

    if errors:
        raise ValueError(f"Configuration errors: {', '.join(errors)}")

    validated_pairs = []
    for pair in pairs:
        pair_config = TradingPairConfig.from_dict(pair)
        volume = VolumeRatioConfig(pair['recovery_amount'], pair['challenge_amount'])

        validated_pairs.append({
            'pair_id': pair_config.pair_id,
            'volume_ratio': volume.ratio,
            'recovery_amount': volume.recovery_amount,
            'challenge_amount': volume.challenge_amount,
            'prop': _account_to_dict(pair_config.prop),
            'broker': _account_to_dict(pair_config.broker)
        })

    validated = {
        'vps_id': config['vps_id'],
        'mother_url': mother_url,
        'auth_token': config['auth_token'],
        'status_interval': status_interval,
        'pairs': validated_pairs
    }

    return validated
