"""Cifratura del config in config.enc e funzioni per i token di autenticazione.
Usa Fernet (AES-128 con HMAC-SHA256), con la chiave salvata in un file a parte.
"""

import hashlib
import logging
import os
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Optional
import yaml
from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

DEFAULT_KEY_PATH = "config.key"
DEFAULT_ENCRYPTED_CONFIG_PATH = "config.enc"


def _set_file_permissions_windows(file_path: Path) -> bool:
    """Con icacls toglie i permessi ereditati e lascia il controllo completo solo all'utente corrente."""
    try:
        file_str = str(file_path.absolute())

        subprocess.run(
            ['icacls', file_str, '/inheritance:r'],
            check=True,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW
        )

        username = os.environ.get('USERNAME', os.environ.get('USER', ''))
        if username:
            subprocess.run(
                ['icacls', file_str, '/grant:r', f'{username}:(F)'],
                check=True,
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW
            )

        logger.debug(f"Set Windows permissions on {file_path}")
        return True

    except subprocess.CalledProcessError as e:
        logger.warning(f"icacls failed: {e}")
        return False
    except Exception as e:
        logger.warning(f"Could not set Windows permissions: {e}")
        return False


def _set_file_permissions(file_path: Path) -> None:
    """Rende il file accessibile solo all'utente corrente, con chmod 600 o icacls su Windows."""
    try:
        if sys.platform == 'win32':
            _set_file_permissions_windows(file_path)
        else:
            file_path.chmod(0o600)
            logger.debug(f"Set Unix permissions (600) on {file_path}")

    except Exception as e:
        logger.warning(f"Could not set file permissions on {file_path}: {e}")


class ConfigCrypto:
    """Cripta e decripta il config con la chiave Fernet salvata in key_path."""

    def __init__(self, key_path: str = DEFAULT_KEY_PATH):
        self.key_path = Path(key_path)
        self._cipher: Optional[Fernet] = None

    @property
    def cipher(self) -> Optional[Fernet]:
        """Restituisce il cipher, creandolo al primo utilizzo."""
        if self._cipher is None:
            self._cipher = self._load_or_create_cipher()
        return self._cipher

    def _load_or_create_cipher(self) -> Optional[Fernet]:
        """Legge la chiave da key_path o ne genera una nuova, salvandola con permessi ristretti."""
        try:
            if self.key_path.exists():
                key = self.key_path.read_bytes()
                logger.debug(f"Loaded encryption key from {self.key_path}")
            else:
                key = Fernet.generate_key()
                self.key_path.write_bytes(key)
                _set_file_permissions(self.key_path)
                logger.info(f"Generated new encryption key: {self.key_path}")

            return Fernet(key)

        except Exception as e:
            logger.error(f"Error loading/creating cipher: {e}")
            return None

    def encrypt_config(self, config: dict, output_path: str = DEFAULT_ENCRYPTED_CONFIG_PATH) -> bool:
        """Converte il config in YAML, lo cripta e lo scrive in output_path, generando la chiave se manca."""
        if not self.cipher:
            logger.error("Cipher not available")
            return False

        try:
            yaml_data = yaml.dump(config, default_flow_style=False)
            encrypted = self.cipher.encrypt(yaml_data.encode('utf-8'))
            Path(output_path).write_bytes(encrypted)
            logger.info(f"Configuration encrypted and saved to {output_path}")

            return True

        except Exception as e:
            logger.error(f"Error encrypting config: {e}")
            return False

    def decrypt_config(self, input_path: str = DEFAULT_ENCRYPTED_CONFIG_PATH) -> Optional[dict]:
        """Decripta input_path e restituisce il config, o None in caso di errore.
        A differenza di encrypt_config non genera una chiave nuova se key_path non esiste.
        """
        if not self.key_path.exists():
            logger.error(f"Encryption key not found: {self.key_path}")
            return None

        if not self.cipher:
            logger.error("Cipher not available")
            return None

        path = Path(input_path)
        if not path.exists():
            logger.error(f"Encrypted config not found: {input_path}")
            return None

        try:
            encrypted = path.read_bytes()
            decrypted = self.cipher.decrypt(encrypted)
            config = yaml.safe_load(decrypted.decode('utf-8'))

            logger.debug(f"Configuration decrypted from {input_path}")
            return config

        except InvalidToken:
            logger.error("Invalid encryption key - cannot decrypt config")
            return None
        except Exception as e:
            logger.error(f"Error decrypting config: {e}")
            return None

    def rotate_key(self, config_path: str = DEFAULT_ENCRYPTED_CONFIG_PATH) -> bool:
        """Cripta di nuovo config_path con una chiave nuova e, se non ci riesce, rimette quella vecchia."""
        try:
            config = self.decrypt_config(config_path)
            if config is None:
                return False

            old_key_path = self.key_path.with_suffix('.key.bak')
            if self.key_path.exists():
                self.key_path.rename(old_key_path)

            self._cipher = None

            if self.encrypt_config(config, config_path):
                if old_key_path.exists():
                    old_key_path.unlink()
                logger.info("Encryption key rotated successfully")
                return True
            else:
                if old_key_path.exists():
                    old_key_path.replace(self.key_path)
                    self._cipher = None
                return False

        except Exception as e:
            logger.error(f"Error rotating key: {e}")
            return False


def generate_token(length: int = 32) -> str:
    """Genera un token casuale URL-safe; length è il numero di byte, non di caratteri."""
    return secrets.token_urlsafe(length)


def hash_token(token: str) -> str:
    """Restituisce lo SHA-256 esadecimale del token."""
    return hashlib.sha256(token.encode()).hexdigest()


def verify_token(token: str, token_hash: str) -> bool:
    """Controlla che il token corrisponda all'hash salvato."""
    return hash_token(token) == token_hash
