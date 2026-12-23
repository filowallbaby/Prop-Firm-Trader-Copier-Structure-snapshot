# PropTrade

Uso PropTrade per copiare le operazioni del mio conto MT5. Con la configurazione di esempio, se apro un lotto long sul master, il programma ne apre uno long sul conto prop e 0,1 short sul broker. Quando chiudo sul master, prova a chiudere anche le altre due posizioni.

Sulla VPS del master gira la [madre](mother/orchestrator). Guarda le posizioni aperte su un solo simbolo, per esempio l'oro, e avvisa le [figlie](child/receiver) quando ne apro o chiudo una o cambio il take profit o lo stop loss. Ogni figlia esegue la copia sulle coppie prop/broker della sua VPS.

## Perché sul broker arriva un decimo di lotto?

Nella [coppia di esempio](child/receiver/config.sample.yaml), `recovery_amount` vale 1000 e `challenge_amount` vale 100000. Il moltiplicatore del broker è `(1000 * 10) / 100000`, cioè 0,1. L'idea è che, a parità di dimensione del contratto, una perdita del 10% sulla challenge corrisponda sul broker a un guadagno vicino a `recovery_amount`. Spread, commissioni e swap restano fuori dal calcolo. Inoltre ogni terminale arrotonda il volume al passo consentito e rispetta i lotti minimi e massimi: se il calcolo dà 0,003 ma il minimo è 0,01, sul broker parte 0,01.

Sul prop, take profit e stop loss restano quelli del master. Sul broker sono scambiati: se sul master imposto solo il take profit, il broker riceve solo lo stop loss. Funziona così anche quando modifico una posizione già aperta.

## Preparare le VPS

Serve Windows con Python 3.10 o successivo. Installa un terminale MT5 per il master e **un terminale distinto per ogni conto** sulle figlie. Due worker sullo stesso `terminal64.exe` si cambierebbero il login a vicenda; la figlia controlla i percorsi e rifiuta quel config. Attiva Algo Trading sui terminali prop e broker.

Su ogni VPS, apri PowerShell nella cartella del progetto:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**Sulla madre**, prepara i token e copia il [config del master](mother/orchestrator/config.sample.yaml):

```powershell
python generate_tokens.py
Copy-Item mother\orchestrator\config.sample.yaml mother\orchestrator\config.yaml
```

Lo script chiede quante figlie ci sono. Copia la lista `auth_tokens` nel config della madre e consegna a ogni figlia il suo `vps_id` e il suo `auth_token`: lo script li stampa una volta e non li salva. Compila `master.login`, `master.password`, `master.server`, il percorso del terminale in `master.path` e il nome preciso dello strumento in `master.symbol`.

Nell'esempio, le figlie si collegano alla porta 8765 (`websocket_port`); la dashboard e l'API usano la 8080 (`api_port`). Puoi cambiarle: devono essere diverse e comprese tra 1024 e 65535. Di default la madre controlla le posizioni ogni mezzo secondo (`check_interval`) e nei log si chiama `mother`.

**Su ciascuna figlia**, dalla stessa cartella:

```powershell
Copy-Item child\receiver\config.sample.yaml child\receiver\config.yaml
```

Imposta il suo `vps_id`, il token e `mother_url` (per esempio `ws://IP_MADRE:8765` su rete privata). In `pairs`, dai a ogni coppia un `pair_id` diverso. Per ciascun conto servono login, password, server, percorso del terminale e simbolo: i nomi dei campi iniziano con `prop_` o `broker_`.

Controlla soprattutto i simboli. La figlia usa `prop_symbol` e `broker_symbol` del suo config. Devono indicare lo stesso strumento di `master.symbol`, anche se un broker lo chiama `XAUUSD.a` e un altro `GOLD`. Il worker prova alcune varianti e scrive il nome scelto nel log e nella dashboard.

### Password e accesso alla rete

Puoi cifrare il config su ogni macchina. Dalla cartella del progetto, esegui **solo il comando per quella VPS**:

```powershell
python encrypt_config.py mother\orchestrator\config.yaml
python encrypt_config.py child\receiver\config.yaml
```

Lo script scrive `config.enc` accanto al file YAML e crea `config.key` se manca. Il programma cerca prima il file cifrato. Dopo averlo verificato puoi togliere il YAML in chiaro; per aggiornare i dati, ricrealo e rilancia lo script con `--force`. La chiave deve restare privata: chi ha sia il file sia la chiave può leggere le password. I config locali, la chiave e i log sono già in `.gitignore`.

La dashboard e la REST API mostrano login, saldi e posizioni senza chiedere una password. Ascoltano su tutte le interfacce e accettano richieste da qualunque origine: tieni `api_port` chiusa a Internet e accedi via VPN o tunnel SSH. Per il collegamento alle figlie, `ws://` trasporta in chiaro anche il token. Usa una rete privata o un proxy TLS con `wss://` e limita l'accesso alla porta. Compila sempre `auth_tokens`: lasciarla vuota disattiva l'autenticazione. Il token non è legato al singolo ID: dai a ogni figlia un ID diverso, perché la madre tiene una sola connessione per ID.

## Prima prova su demo

Parti con il master senza posizioni aperte sul simbolo. Dalla cartella del progetto sulla VPS madre:

```powershell
cd mother\orchestrator
python main.py
```

Poi, su ciascuna VPS figlia:

```powershell
cd child\receiver
python main.py
```

Ogni programma cerca `config.yaml` nella propria cartella, a meno che tu non imposti `CONFIG_PATH`. I campi mancanti bloccano l'avvio; un percorso MT5 inesistente produce solo un avviso. Guarda i log prima di provare un ordine: se un conto non si collega all'avvio, il programma non riprova il login. Una figlia può quindi copiare su un lato della coppia senza avere l'altro collegato.

Se cade solo il WebSocket, la figlia prova a ricollegarsi dopo 5 secondi, poi raddoppia l'attesa fino a 60. **Non recupera i segnali passati mentre era offline.** Madre e figlie scrivono in console e in un file con la data di avvio: `logs\mother_AAAAMMGG.log` o `logs\child_AAAAMMGG.log`. I worker MT5 scrivono solo in console. Con Ctrl+C la figlia aspetta che il segnale in corso finisca, poi scollega i conti.

## Cosa si vede nella dashboard

Apri `http://IP_MADRE:8080/dashboard` sulla rete privata, usando la tua `api_port`. Vedi le figlie collegate, le posizioni aperte e **il profitto flottante**: appena una posizione viene chiusa, il suo risultato esce dal totale. La pagina riceve un aggiornamento dopo ogni trade e ogni `status_interval` secondi (5 nell'esempio).

Se ti servono i dati direttamente, su `/docs` trovi l'API di FastAPI. Le chiamate più utili sono:

| GET | Cosa trovi |
| --- | --- |
| `/`, `/api/connected` | Stato del servizio e ID delle figlie collegate. |
| `/api/summary` | Conteggi e profitti flottanti di prop e broker. |
| `/api/vps`, `/api/vps/{vps_id}` | Stato delle figlie e delle loro coppie, anche offline; un ID mai registrato restituisce 404. |
| `/api/master/positions`, `/api/signals` | Posizioni del master all'ultimo controllo e segnali di apertura ancora attivi. I segnali conservano TP e SL dell'apertura. |
| `/api/history?limit=100` | Ultimi risultati mandati dalle figlie. La madre ne tiene al massimo 1000 in memoria. |

La dashboard usa `/ws/dashboard`. Sul WebSocket tra madre e figlie, invece, passano i segnali di trading e le risposte delle singole coppie. Il formato JSON e i tipi di messaggio sono in [shared/protocol.py](shared/protocol.py).

## Prima di riavviare

La copia segue aperture, chiusure **totali** e modifiche di TP/SL sul simbolo del master. Una chiusura parziale non viene copiata. Un ordine pendente arriva alle figlie solo se viene eseguito sul master.

I ticket vivono in memoria. Se riavvii una figlia mentre ha posizioni aperte, perde il collegamento con i ticket del master: quelle posizioni vanno gestite a mano. Se riavvii la madre, al primo controllo rivede le posizioni aperte come nuove. Una figlia già collegata che conosce il ticket lo ignora; una che riceve il segnale e non lo conosce può aprire al prezzo del momento. Ecco perché conviene riavviare la madre a posizioni chiuse.

Provalo su conti demo prima di usare soldi veri. Puoi perdere su entrambi i lati e non do garanzie sul risultato. Leggi anche le regole della tua prop firm: copy trading e coperture tra conti possono costarti la challenge o il payout.

Tutti i diritti riservati. Il progetto non ha una licenza di riutilizzo.
