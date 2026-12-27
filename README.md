# APOD Italiano – bot Telegram

Bot Telegram schedulato, senza server e a costo zero, che ogni mattina:

1. recupera l'ultima NASA *Astronomy Picture of the Day* dall'endpoint `https://science.nasa.gov/wp-json/wp/v2/apod-basic`;
2. traduce titolo e spiegazione in italiano con Groq (`openai/gpt-oss-120b`, sovrascrivibile con `GROQ_MODEL`), con vincoli di lessico astrofisico;
3. pubblica nel gruppo Telegram la foto (ridotta a max 2560 px e caricata direttamente) con didascalia, oppure solo testo e link per video/iframe.

Il bot è solo in uscita: nessun webhook, nessun comando interattivo.

## Orario

Ogni giorno alle **07:30 `Europe/Rome`** (CET/CEST gestiti automaticamente): il workflow ha due cron UTC (`30 5` e `30 6`) e lo script scarta l'esecuzione che cade prima delle 07:00 ora italiana; `last_date.txt` impedisce il doppio invio. Gli scheduler gratuiti di GitHub Actions possono ritardare l'avvio di alcuni minuti (a volte oltre).

Il commit automatico di `last_date.txt` mantiene attivo il repository ed evita la disattivazione degli schedule dopo 60 giorni senza attività.

## Attivazione (5 passaggi)

1. **Bot Telegram** – in Telegram apri `@BotFather`, invia `/newbot`, scegli nome e username, salva il token.
2. **Gruppo e chat ID** – aggiungi il bot al gruppo con permesso di inviare messaggi e foto (ad admin solo se il gruppo blocca i media ai membri standard). Invia nel gruppo `/test@NomeDelTuoBot` (necessario: la *Group Privacy Mode* è attiva di default e il bot non vede i messaggi normali). Apri nel browser `https://api.telegram.org/bot<TOKEN>/getUpdates` e copia il valore di `"chat":{"id": ...}` (nei supergruppi inizia con `-100`).
3. **Groq** – su `console.groq.com` crea una API key gratuita (formato `gsk_...`, nessuna carta richiesta).
4. **Secrets** – nel repository: *Settings → Secrets and variables → Actions → New repository secret*, crea:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID` (più gruppi: id separati da virgola, senza spazi, es. `-1001111111111,-1002222222222`)
   - `GROQ_API_KEY`

   Se il commit di `last_date.txt` fallisce con errore 403: *Settings → Actions → General → Workflow permissions → Read and write permissions → Save*.
5. **Primo test** – *Actions → APOD Italiano → Run workflow*.

### Test locale (Windows, PowerShell)

```powershell
pip install requests tzdata pillow
$env:TELEGRAM_BOT_TOKEN = "..."
$env:TELEGRAM_CHAT_ID = "-100..."
$env:GROQ_API_KEY = "gsk_..."
# opzionale: $env:GROQ_MODEL = "openai/gpt-oss-20b"
python apod_it_bot.py
```

Senza `STATE_FILE` l'esecuzione locale invia sempre, anche se l'APOD è già stata pubblicata.

## Quiz settimanale (`quiz_bot.py`)

La domenica alle 10:30 un quiz, il lunedì alla stessa ora la chiusura; la soluzione con foto esce solo per «Il dettaglio». Si alternano «Il dettaglio» (da quale di quattro foto viene un particolare) e «Luce fossile» (che cosa c'era sulla Terra quando partì la luce). Il materiale viene dall'archivio APOD, una settimana per volta da gennaio 2006.

- **Interruttore:** `quiz_config.json`, `"attivo": true` oppure `false`; `dal` è la data del primo quiz. Vale solo per il gruppo principale.
- **Prova:** *Actions → Quiz di prova → Run workflow*. Pubblica solo nel gruppo di prova; `simula` non pubblica nulla.
- **Ripetizioni:** impronte delle foto e oggetti già usati sono in `quiz_stato.json`.
- **Sospensione:** sei quiz consecutivi sotto i cinque votanti fermano la rubrica, con un avviso nel solo gruppo di prova.

Fonti della tabella delle epoche: International Chronostratigraphic Chart (ICS); Hublin et al. 2017, *Nature* 546, 289 (*Homo sapiens*, circa 300.000 anni); Villmoare et al. 2015, *Science* 347, 1352 (genere *Homo*, 2,8 milioni di anni); Bajpai e Gingerich 1998, *PNAS* 95, 15464 (archeoceti).
