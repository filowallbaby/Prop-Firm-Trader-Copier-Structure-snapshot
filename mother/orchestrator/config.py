"""Lettura e validazione della configurazione della VPS madre."""

import logging
import sys
from pathlib import Path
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

logger = logging.getLogger(__name__)


def load_config(config_path: str = "config.yaml") -> dict:
    """Carica e valida la configurazione della madre.
    Prova prima il file .enc, con il config.key della stessa cartella, poi lo YAML in chiaro.
    """
    path = Path(config_path)
    encrypted_path = path.with_suffix('.enc')

    config = None

    if encrypted_path.exists():
        logger.info(f"Loading encrypted configuration: {encrypted_path}")
        crypto = ConfigCrypto(key_path=str(path.with_name(DEFAULT_KEY_PATH)))
        config = crypto.decrypt_config(str(encrypted_path))

    if config is None and path.exists():
        logger.info(f"Loading plain configuration: {path}")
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
    logger.info(f"  Master: {validated['master']['login']}@{validated['master']['server']}")
    logger.info(f"  Symbol: {validated['master']['symbol']}")
    logger.info(f"  WebSocket port: {validated['websocket_port']}")
    logger.info(f"  API port: {validated['api_port']}")

    return validated


def validate_config(config: dict) -> dict:
    """Valida i campi e restituisce la configurazione, con i valori di default per quelli facoltativi."""
    if not isinstance(config, dict):
        raise ValueError("Configuration errors: configuration must be a mapping")

    errors = []

    required_top = ['master', 'websocket_port', 'api_port']
    for field in required_top:
        if field not in config:
            errors.append(f"Missing required field: {field}")

    if errors:
        raise ValueError(f"Configuration errors: {', '.join(errors)}")

    if not isinstance(config['master'], dict):
        raise ValueError("Configuration errors: master must be a mapping")

    master_required = ['login', 'password', 'server', 'path', 'symbol']
    for field in master_required:
        if field not in config['master']:
            errors.append(f"Missing master field: {field}")

    if errors:
        raise ValueError(f"Configuration errors: {', '.join(errors)}")

    master = config['master']

    if not isinstance(master['login'], int) or master['login'] <= 0:
        errors.append("master.login must be a positive integer")

    if not isinstance(master['password'], str) or not master['password'].strip():
        errors.append("master.password must be a non-empty string")

    if not isinstance(master['server'], str) or not master['server'].strip():
        errors.append("master.server must be a non-empty string")

    if not isinstance(master['path'], str) or not master['path'].strip():
        errors.append("master.path must be a non-empty string")

    if not isinstance(master['symbol'], str) or not master['symbol'].strip():
        errors.append("master.symbol must be a non-empty string")

    mt5_path = Path(master['path'])
    if not mt5_path.exists():
        logger.warning(f"MT5 path does not exist: {mt5_path}")

    if not isinstance(config['websocket_port'], int) or not (1024 <= config['websocket_port'] <= 65535):
        errors.append("websocket_port must be an integer between 1024 and 65535")

    if not isinstance(config['api_port'], int) or not (1024 <= config['api_port'] <= 65535):
        errors.append("api_port must be an integer between 1024 and 65535")

    if config['websocket_port'] == config['api_port']:
        errors.append("websocket_port and api_port must be different")

    vps_id = config.get('vps_id', 'mother')
    if not isinstance(vps_id, str) or not vps_id.strip():
        errors.append("vps_id must be a non-empty string")

    check_interval = config.get('check_interval', 0.5)
    if isinstance(check_interval, bool) or not isinstance(check_interval, (int, float)) or check_interval <= 0:
        errors.append("check_interval must be a positive number")

    auth_tokens = config.get('auth_tokens') or []
    if not isinstance(auth_tokens, list) or not all(isinstance(t, str) and t.strip() for t in auth_tokens):
        errors.append("auth_tokens must be a list of non-empty strings")

    if errors:
        raise ValueError(f"Configuration errors: {', '.join(errors)}")

    validated = {
        'vps_id': vps_id,
        'master': {
            'login': master['login'],
            'password': master['password'],
            'server': master['server'],
            'path': master['path'],
            'symbol': master['symbol'].strip()
        },
        'websocket_port': config['websocket_port'],
        'api_port': config['api_port'],
        'auth_tokens': auth_tokens,
        'check_interval': check_interval
    }

    return validated


def save_config(config: dict, config_path: str = "config.yaml", encrypt: bool = True) -> bool:
    """Salva la configurazione, di default criptata nel file .enc accanto a config_path."""
    try:
        if encrypt:
            crypto = ConfigCrypto(key_path=str(Path(config_path).with_name(DEFAULT_KEY_PATH)))
            encrypted_path = Path(config_path).with_suffix('.enc')
            return crypto.encrypt_config(config, str(encrypted_path))
        else:
            with open(config_path, 'w', encoding='utf-8') as f:
                yaml.dump(config, f, default_flow_style=False)
            logger.info(f"Configuration saved to {config_path}")
            return True

    except Exception as e:
        logger.error(f"Error saving configuration: {e}")
        return False
