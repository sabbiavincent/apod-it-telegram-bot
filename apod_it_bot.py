import functools
import html
import io
import json
import os
import re
import sys
import time
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageOps

APOD_ENDPOINT = "https://science.nasa.gov/wp-json/wp/v2/apod-basic"
GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
USER_AGENT = "APOD-IT-TelegramBot/1.0"

# Margini prudenziali sotto i limiti Telegram (1024 per didascalia, 4096 per messaggio).
CAPTION_PLAIN_LIMIT = 980
MESSAGE_CHUNK_LIMIT = 3600

# Telegram scarica foto via URL solo fino a 5 MB: l'immagine HD viene quindi
# scaricata, ridotta al lato lungo massimo indicato e caricata in multipart
# (limite 10 MB, somma lati <= 10.000 px). 2560 px = risoluzione massima
# con cui Telegram conserva comunque le foto.
PHOTO_MAX_SIDE = 2560
PHOTO_MAX_BYTES = 9_500_000
Image.MAX_IMAGE_PIXELS = 400_000_000

SYSTEM_PROMPT = """Sei un traduttore tecnico-scientifico di astrofisica e astronomia dall'inglese all'italiano.
Traduci fedelmente titolo e spiegazione della "Astronomy Picture of the Day" (NASA APOD) in italiano naturale, rigoroso e accurato.

Regole vincolanti:
- Usa la terminologia astronomica e astrofisica italiana standard (es. "redshift" o "spostamento verso il rosso" in modo coerente, "disco di accrescimento", "nebulosa a emissione", "regione H II", "vento stellare", "moto proprio", "lente gravitazionale", "spettro continuo/a righe", "magnitudine apparente", "anno luce", "parsec").
- Preserva invariati sigle e identificativi di catalogo (M, NGC, IC, Arp, Sh2, HD, Abell, SN, GRB, ecc.), nomi di missioni/strumenti/telescopi e unità fisiche.
- Non riassumere, non semplificare divulgativamente, non aggiungere fatti o spiegazioni non presenti nel testo originale.
- Non usare Markdown né tag HTML nei campi tradotti.
- Rispondi esclusivamente con un oggetto JSON valido nel formato:
  {"title_it": "...", "explanation_it": "..."}"""


class _HTMLToText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in ("p", "br", "div"):
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def get_text(self) -> str:
        text = "".join(self.parts)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r" *\n *", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    parser = _HTMLToText()
    parser.feed(raw)
    return parser.get_text()


def fetch_latest_apod() -> dict[str, str]:
    resp = requests.get(
        APOD_ENDPOINT,
        timeout=30,
        headers={"User-Agent": USER_AGENT},
    )
    resp.raise_for_status()
    payload = resp.json()
    entry = payload[0] if isinstance(payload, list) else payload

    explanation = strip_html(entry.get("explanation"))
    explanation = re.sub(r"^Explanation:\s*", "", explanation, flags=re.IGNORECASE)

    credit = strip_html(entry.get("copyright")) or strip_html(entry.get("credit"))
    permalink = (
        entry.get("permalink")
        or entry.get("url")
        or "https://science.nasa.gov/apod/"
    )

    return {
        "date": str(entry.get("date", "")).strip(),
        "title": strip_html(entry.get("title")),
        "explanation": explanation,
        "credit": credit,
        "media_type": str(entry.get("media_type", "")).strip().lower(),
        "hdurl": str(entry.get("hdurl") or "").strip(),
        "permalink": str(permalink).strip(),
    }


def translate_with_groq(
    title: str, explanation: str, api_key: str, model: str
) -> tuple[str, str]:
    user_payload = json.dumps(
        {"title": title, "explanation": explanation}, ensure_ascii=False
    )
    body = {
        "model": model,
        "temperature": 0.2,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_payload},
        ],
    }
    resp = requests.post(
        GROQ_ENDPOINT,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=body,
        timeout=60,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"].strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content)

    translated = json.loads(content)
    title_it = str(translated["title_it"]).strip()
    explanation_it = str(translated["explanation_it"]).strip()
    if not title_it or not explanation_it:
        raise ValueError("Risposta JSON Groq priva di title_it o explanation_it.")
    return title_it, explanation_it


@functools.lru_cache(maxsize=2)
def prepare_photo(url: str) -> bytes:
    """Scarica l'immagine HD e la ricodifica in JPEG entro i limiti Telegram."""
    resp = requests.get(url, timeout=120, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    img = Image.open(io.BytesIO(resp.content))
    img.draft("RGB", (PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE), Image.LANCZOS)
    w, h = img.size
    if max(w, h) / max(1, min(w, h)) > 20:
        raise ValueError(f"Rapporto lati {w}x{h} oltre il limite Telegram (20).")

    for quality in (90, 82, 74, 66):
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality, optimize=True)
        data = buf.getvalue()
        if len(data) <= PHOTO_MAX_BYTES:
            return data
    raise ValueError("Immagine ancora oltre 10 MB dopo la ricompressione.")


def chunk_plain_text(text: str, max_len: int) -> list[str]:
    """Spezza il testo su paragrafi/spazi rispettando max_len dopo html.escape."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""

    def fits(candidate: str) -> bool:
        return len(html.escape(candidate)) <= max_len

    for para in paragraphs:
        trial = f"{current}\n\n{para}" if current else para
        if fits(trial):
            current = trial
            continue

        if current:
            chunks.append(current)
            current = ""

        if fits(para):
            current = para
        else:
            words = para.split()
            for word in words:
                trial_w = f"{current} {word}" if current else word
                if fits(trial_w):
                    current = trial_w
                else:
                    if current:
                        chunks.append(current)
                    current = word if fits(word) else word[:max_len]
    if current:
        chunks.append(current)
    return chunks or [""]


def tg_call(
    token: str,
    method: str,
    payload: dict[str, Any],
    files: dict[str, Any] | None = None,
) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    for attempt in range(4):
        if files:
            resp = requests.post(url, data=payload, files=files, timeout=90)
        else:
            resp = requests.post(url, json=payload, timeout=45)
        try:
            data = resp.json()
        except ValueError:
            data = {"ok": False, "status": resp.status_code, "body": resp.text[:300]}
        if resp.ok and data.get("ok"):
            return data
        # 429: modalità lenta del gruppo o limite di frequenza: attende e riprova.
        retry_after = (data.get("parameters") or {}).get("retry_after")
        if resp.status_code == 429 and retry_after and retry_after <= 300 and attempt < 3:
            print(f"Telegram {method}: attendo {retry_after} s (429).", file=sys.stderr)
            time.sleep(int(retry_after) + 1)
            continue
        break
    raise RuntimeError(f"Telegram {method} fallito: {data}")


def send_apod(
    token: str,
    chat_id: str,
    apod: dict[str, str],
    title_it: str,
    explanation_it: str,
) -> None:
    date_esc = html.escape(apod["date"])
    title_esc = html.escape(title_it)
    link_esc = html.escape(apod["permalink"], quote=True)
    credit_line = (
        f"\nCrediti: {html.escape(apod['credit'])}" if apod["credit"] else ""
    )
    source_line = f'\n\n<a href="{link_esc}">Pagina originale NASA APOD</a>'
    header_html = f"<b>{title_esc}</b>\n<i>APOD · {date_esc}</i>"

    def send_text_chunks(prefix_html: str, body: str, footer_html: str) -> None:
        chunks = chunk_plain_text(body, MESSAGE_CHUNK_LIMIT)
        for idx, chunk in enumerate(chunks):
            parts = []
            if idx == 0 and prefix_html:
                parts.append(prefix_html)
            parts.append(html.escape(chunk))
            if idx == len(chunks) - 1 and footer_html:
                parts.append(footer_html)
            tg_call(
                token,
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": "\n\n".join(parts),
                    "parse_mode": "HTML",
                },
            )

    def send_photo(caption: str, photo: bytes) -> None:
        tg_call(
            token,
            "sendPhoto",
            {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"},
            files={"photo": ("apod.jpg", photo, "image/jpeg")},
        )

    if apod["media_type"] == "image" and apod["hdurl"]:
        credit_plain = f"\nCrediti: {apod['credit']}" if apod["credit"] else ""
        full_plain_len = len(
            f"{title_it}\nAPOD · {apod['date']}\n\n{explanation_it}{credit_plain}\n\nPagina originale NASA APOD"
        )
        short_caption = f"{header_html}{credit_line}"

        caption_complete = full_plain_len <= CAPTION_PLAIN_LIMIT
        try:
            photo = prepare_photo(apod["hdurl"])
            if caption_complete:
                send_photo(
                    f"{header_html}\n\n{html.escape(explanation_it)}{credit_line}{source_line}",
                    photo,
                )
            else:
                send_photo(short_caption, photo)
        except (RuntimeError, ValueError, OSError, requests.RequestException) as exc:
            # Fallback se il download/ricodifica o sendPhoto falliscono.
            print(f"Invio foto fallito, ripiego su sendMessage: {exc}", file=sys.stderr)
            hd_esc = html.escape(apod["hdurl"], quote=True)
            fallback_footer = (
                f'{credit_line.strip()}\n<a href="{hd_esc}">Immagine HD</a> · '
                f'<a href="{link_esc}">Pagina originale NASA APOD</a>'
            ).strip()
            send_text_chunks(header_html, explanation_it, fallback_footer)
            return
        # Foto inviata: il testo segue fuori dal try, così un suo errore
        # non provoca un secondo invio con intestazione duplicata.
        if not caption_complete:
            send_text_chunks("", explanation_it, source_line.strip())
        return

    # Gestione video / iframe
    media_note = (
        f"<i>Contenuto odierno ({html.escape(apod['media_type'] or 'media')})</i>"
    )
    send_text_chunks(
        f"{header_html}\n{media_note}",
        explanation_it,
        f"{credit_line.strip()}{source_line}".strip(),
    )


def main() -> None:
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        if datetime.now(ZoneInfo("Europe/Rome")).hour < 7:
            print("Prima delle 07:00 ora italiana: salto.")
            return

    tg_token = os.environ["TELEGRAM_BOT_TOKEN"]
    # Uno o più chat_id separati da virgola (es. "-1001111111111,-1002222222222").
    tg_chat_ids = [
        c.strip() for c in os.environ["TELEGRAM_CHAT_ID"].split(",") if c.strip()
    ]
    if not tg_chat_ids:
        raise RuntimeError("TELEGRAM_CHAT_ID vuoto.")
    groq_api_key = os.environ["GROQ_API_KEY"]
    groq_model = os.environ.get("GROQ_MODEL", DEFAULT_GROQ_MODEL)
    state_file = os.environ.get("STATE_FILE", "").strip()

    apod = fetch_latest_apod()
    if not apod["date"] or not apod["explanation"]:
        raise RuntimeError(f"Payload NASA APOD incompleto: {apod}")

    if state_file:
        path = Path(state_file)
        last_date = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        if last_date == apod["date"]:
            print(f"APOD {apod['date']} già inviata: salto.")
            return

    title_it, explanation_it = translate_with_groq(
        apod["title"], apod["explanation"], groq_api_key, groq_model
    )
    failures: list[str] = []
    for chat_id in tg_chat_ids:
        try:
            send_apod(tg_token, chat_id, apod, title_it, explanation_it)
            print(f"Inviata APOD {apod['date']} a {chat_id}.")
        except Exception as exc:  # un gruppo in errore non blocca gli altri
            print(f"Invio a {chat_id} fallito: {exc}", file=sys.stderr)
            failures.append(chat_id)

    if len(failures) == len(tg_chat_ids):
        raise RuntimeError("Invio fallito in tutte le chat.")

    # Salva la data anche con errori parziali, per non duplicare l'invio
    # nei gruppi già serviti; l'esecuzione viene poi segnalata come fallita.
    if state_file:
        Path(state_file).write_text(apod["date"] + "\n", encoding="utf-8")

    print(f"APOD {apod['date']} ({apod['media_type']}) tradotta con {groq_model}.")
    if failures:
        raise RuntimeError(f"Invio fallito in: {', '.join(failures)}")


if __name__ == "__main__":
    main()
