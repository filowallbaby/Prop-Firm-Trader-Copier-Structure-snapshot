"""Genera i token con cui le figlie si autenticano sulla madre.
Non salva nulla: i token vanno copiati a mano nei config.yaml di madre e figlie.
"""

import secrets


def generate_token(length: int = 32) -> str:
    """Genera un token URL-safe, di 43 caratteri con i 32 byte di default."""
    return secrets.token_urlsafe(length)


def main() -> None:
    """Chiede il numero di figlie (3 se la risposta è vuota o non valida) e stampa i token."""
    print("=" * 60)
    print("GENERATORE TOKEN - PropTrade System")
    print("=" * 60)
    print()

    try:
        num_tokens = int(input("Quante VPS figlie hai? [default: 3]: ").strip() or "3")
    except ValueError:
        num_tokens = 3
    if num_tokens < 1:
        num_tokens = 3

    print()
    print("-" * 60)
    print("TOKEN GENERATI (da copiare nel config.yaml della madre)")
    print("-" * 60)
    print()
    print("auth_tokens:")

    tokens = []
    for i in range(1, num_tokens + 1):
        token = generate_token()
        tokens.append((f"child_{i}", token))
        print(f'  - "{token}"  # child_{i}')

    print()
    print("-" * 60)
    print("CONFIGURAZIONE DI OGNI VPS FIGLIA")
    print("-" * 60)

    for vps_id, token in tokens:
        print()
        print(f"[{vps_id}] config.yaml:")
        print(f'vps_id: "{vps_id}"')
        print(f'auth_token: "{token}"')

    print()
    print("IMPORTANTE: i token non vengono salvati da nessuna parte, copiali adesso.")

    input("\nPremi INVIO per uscire...")


if __name__ == "__main__":
    main()
