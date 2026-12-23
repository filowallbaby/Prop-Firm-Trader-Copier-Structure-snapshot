"""Cripta il config.yaml di una VPS in config.enc, nella stessa cartella.
Dalla cartella principale si lancia con python encrypt_config.py mother/orchestrator/config.yaml.
"""

import argparse
import sys
from pathlib import Path

import yaml

from shared.crypto import ConfigCrypto, DEFAULT_KEY_PATH


def main() -> int:
    """Cripta il file indicato con il config.key della sua cartella, creando la chiave se manca."""
    parser = argparse.ArgumentParser(description="Cripta un config.yaml in config.enc")
    parser.add_argument("config", help="percorso del config.yaml da criptare")
    parser.add_argument("--force", action="store_true", help="sovrascrive un config.enc esistente")
    args = parser.parse_args()

    yaml_path = Path(args.config)
    enc_path = yaml_path.with_suffix('.enc')
    key_path = yaml_path.with_name(DEFAULT_KEY_PATH)

    if not yaml_path.is_file():
        print(f"File non trovato: {yaml_path}")
        return 1

    if enc_path.exists() and not args.force:
        print(f"{enc_path} esiste già, usa --force per sovrascriverlo.")
        return 1

    try:
        with open(yaml_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
    except yaml.YAMLError as e:
        mark = getattr(e, 'problem_mark', None)
        where = f" (riga {mark.line + 1})" if mark else ""
        print(f"{yaml_path} non è un YAML valido{where}.")
        return 1

    if not isinstance(config, dict) or not config:
        print(f"{yaml_path} è vuoto o non contiene una configurazione.")
        return 1

    new_key = not key_path.exists()
    crypto = ConfigCrypto(key_path=str(key_path))
    if not crypto.encrypt_config(config, str(enc_path)):
        print("Cifratura non riuscita.")
        return 1

    print("=" * 60)
    print("CONFIGURAZIONE CRIPTATA - PropTrade System")
    print("=" * 60)
    print()
    print(f"File criptato: {enc_path}")
    print(f"Chiave:        {key_path}{' (nuova)' if new_key else ' (esistente)'}")
    print()
    print(f"IMPORTANTE: {key_path.name} deve restare solo su questa macchina e non va")
    print(f"mai committato o condiviso. Senza la chiave, {enc_path.name} non si può leggere.")
    print()
    print(f"Ora puoi cancellare {yaml_path}: il programma legge {enc_path.name}.")
    print(f"Per cambiare la configurazione ricrea {yaml_path.name} e rilancia con --force.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
