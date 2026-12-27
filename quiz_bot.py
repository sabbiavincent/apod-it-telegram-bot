"""Quiz automatici del lagapodbot: «Il dettaglio» e «Luce fossile».

La risposta esatta non è mai decisa da un modello linguistico: nel dettaglio
la conosce il codice che ha ritagliato la foto; in Luce fossile viene dalla
distanza scritta nel testo NASA, confrontata con la tabella fissa EPOCHE.
"""

import argparse
import functools
import html
import io
import json
import math
import os
import random
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

from apod_it_bot import (
    APOD_ENDPOINT,
    DEFAULT_GROQ_MODEL,
    GROQ_ENDPOINT,
    USER_AGENT,
    strip_html,
    tg_call,
)

GRUPPO_PRINCIPALE = "noiuniverso"
MAX_MEMBRI_PROVA = 5  # bot compreso: oltre, non è il gruppo di prova
INIZIO_ARCHIVIO = date(2006, 1, 1)
LATO_MINIMO = 700
SOGLIA_VOTANTI, SETTIMANE_SOGLIA = 5, 6
SEGNAPOSTO = "news-thumbnail"  # logo NASA al posto delle foto mancanti

# (da, a, etichetta, spiegazione): anni fa. Gli intervalli non si toccano,
# così una distanza vicina a un confine viene scartata. Fonti nel README.
EPOCHE: list[tuple[float, float, str, str]] = [
    (540, 1540, "Il Medioevo europeo",
     "Per convenzione il Medioevo va dal 476 al 1492."),
    (1560, 2040, "L'Impero romano",
     "L'Impero nasce nel 27 a.C.; quello d'Occidente cade nel 476."),
    (4200, 4700, "L'Egitto delle grandi piramidi",
     "Le grandi piramidi risalgono all'Antico Regno, circa 2700-2200 a.C."),
    (12e3, 110e3, "L'ultima glaciazione",
     "L'ultimo periodo glaciale finì circa 11.700 anni fa."),
    (130e3, 300e3, "I primi Homo sapiens",
     "I fossili di Homo sapiens più antichi noti hanno circa 300.000 anni."),
    (1.9e6, 2.8e6, "I primi rappresentanti del genere Homo",
     "Il più antico fossile attribuito al genere Homo ha circa 2,8 milioni di anni."),
    (5.4e6, 23e6, "Le scimmie antropomorfe del Miocene",
     "Il Miocene va da circa 23 a 5,3 milioni di anni fa."),
    (35e6, 49e6, "Le balene primitive dell'Eocene",
     "Le balene primitive, gli archeoceti, compaiono circa 50 milioni di anni fa."),
    (67e6, 230e6, "I dinosauri del Mesozoico",
     "I dinosauri dominano fino all'estinzione di 66 milioni di anni fa."),
    (300e6, 358e6, "Le grandi foreste del Carbonifero",
     "Il Carbonifero va da circa 359 a 299 milioni di anni fa."),
    (360e6, 418e6, "I pesci corazzati del Devoniano",
     "Il Devoniano va da circa 419 a 359 milioni di anni fa."),
]
MOLT = {"": 1, "thousand": 1e3, "million": 1e6}
NUM = r"(\d[\d,]*(?:\.\d+)?)(?:\s+(thousand|million))?[\s-]+light[\s-]?years?"
# Solo formule che esprimono una distanza da noi, mai un diametro.
RE_DISTANZA = [
    re.compile(NUM + r"\s+(?:away|distant|from (?:the )?(?:Earth|Sun|us)\b)", re.I),
    re.compile(r"\bdistance of (?:about |some |around |approximately |only |nearly )?" + NUM, re.I),
]


def riprova(f: Any, *args: Any, **kw: Any) -> Any:
    """Ripete dopo una caduta di rete. Solo per letture: ripetere un invio creerebbe doppioni."""
    for attesa in (3, 10, 30):
        try:
            return f(*args, **kw)
        except (requests.ConnectionError, requests.Timeout) as exc:
            print(f"Rete: {type(exc).__name__}, riprovo fra {attesa} s.", file=sys.stderr)
            time.sleep(attesa)
    return f(*args, **kw)


# ---------------------------------------------------------------- archivio

@functools.lru_cache(maxsize=64)
def pagina(n: int) -> tuple[dict[str, Any], ...]:
    r = riprova(requests.get, APOD_ENDPOINT, params={"page": n}, timeout=90,
                     headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    dati = r.json()
    if not isinstance(dati, list) or not dati:
        raise RuntimeError(f"Archivio NASA: pagina {n} vuota.")
    return tuple(dati)


def pulisci_crediti(t: str) -> str:
    t = re.sub(r"\s+", " ", t).strip()
    return re.sub(r"^(?:(?:Image|Illustration|Photo)\s+)?(?:Credits?(?:\s*(?:&|and)\s*Copyright)?|Copyright)\s*:\s*", "", t, flags=re.I)


def settimana(inizio: date) -> list[dict[str, str]]:
    """Le APOD dei sette giorni da `inizio`, in ordine di data."""
    fine = inizio + timedelta(days=6)
    ultima = date.fromisoformat(pagina(1)[0]["date"])
    if fine > ultima:
        raise RuntimeError("Archivio esaurito.")
    n = max(1, (ultima - fine).days // 25 + 1)
    for _ in range(30):  # corregge la stima della pagina di partenza
        if n > 1 and pagina(n)[0]["date"] < fine.isoformat():
            n -= 1
        elif pagina(n)[-1]["date"] > fine.isoformat():
            n += 1
        else:
            break
    voci: dict[str, dict[str, str]] = {}
    for k in (n, n + 1):
        for v in pagina(k):
            if inizio.isoformat() <= v["date"] <= fine.isoformat():
                testo = re.sub(r"^Explanation:\s*", "", strip_html(v.get("explanation")))
                voci[v["date"]] = {
                    "data": v["date"],
                    "titolo": strip_html(v.get("title")),
                    "testo": re.sub(r"\s+", " ", testo),
                    "crediti": pulisci_crediti(strip_html(v.get("copyright")) or strip_html(v.get("credit"))),
                    "tipo": str(v.get("media_type", "")).lower(),
                    "foto": str(v.get("hdurl") or ""),
                    "link": str(v.get("permalink") or "https://science.nasa.gov/apod/"),
                }
        if pagina(k)[-1]["date"] < inizio.isoformat():
            break
    return [voci[d] for d in sorted(voci)]


def apri_foto(v: dict[str, str]) -> Image.Image | None:
    if v["tipo"] != "image" or not v["foto"] or SEGNAPOSTO in v["foto"]:
        return None
    try:
        r = riprova(requests.get, v["foto"], timeout=120, headers={"User-Agent": USER_AGENT})
        r.raise_for_status()
        img = Image.open(io.BytesIO(r.content))
        img.draft("RGB", (2560, 2560))
        img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as exc:
        print(f"Foto {v['data']} scartata: {exc}", file=sys.stderr)
        return None
    w, h = img.size
    if min(w, h) < LATO_MINIMO or max(w, h) / min(w, h) > 2.5:
        return None
    img.thumbnail((2560, 2560), Image.LANCZOS)
    return img


def impronta(img: Image.Image) -> str:
    """dHash a 64 bit: foto uguali o quasi hanno impronte vicine."""
    p = img.convert("L").resize((9, 8), Image.LANCZOS)
    px = list(p.tobytes())
    bit = 0
    for r in range(8):
        for c in range(8):
            bit = bit << 1 | (px[r * 9 + c] > px[r * 9 + c + 1])
    return f"{bit:016x}"


def gia_vista(h: str, viste: list[str]) -> bool:
    return any((int(h, 16) ^ int(v, 16)).bit_count() <= 6 for v in viste)


# ----------------------------------------------------------------- grafica

def carattere(dim: int) -> Any:
    return ImageFont.load_default(size=dim)


def jpeg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def scegli_ritaglio(img: Image.Image, rng: random.Random) -> tuple[int, int, int, int] | None:
    """Riquadro ricco di particolari, scelto a caso fra i migliori."""
    w, h = img.size
    lato = int(min(w, h) * 0.26)
    grigio = img.convert("L")
    bordi = grigio.filter(ImageFilter.GaussianBlur(2)).filter(ImageFilter.FIND_EDGES)
    m = int(min(w, h) * 0.06)  # evita cornici e firme ai margini
    prove = []
    for _ in range(160):
        x, y = rng.randint(m, w - m - lato), rng.randint(m, h - m - lato)
        box = (x, y, x + lato, y + lato)
        media = ImageStat.Stat(grigio.crop(box))
        if not 18 < media.mean[0] < 238 or media.stddev[0] < 14:
            continue
        # terza parte meno ricca: penalizza riquadri quasi vuoti
        z = bordi.crop(box).resize((3, 3), Image.BOX)
        valori = sorted(z.tobytes())
        prove.append((valori[3] * 2 + sum(valori) / 9, box))
    if not prove:
        return None
    prove.sort(reverse=True)
    return rng.choice(prove[: max(1, len(prove) // 8)])[1]


def ordine_difficolta(foto: list[Image.Image], rng: random.Random) -> list[int]:
    """Prima le due foto più simili per colore: il quiz non si risolve a colpo d'occhio."""
    ist = [f.resize((64, 64)).quantize(palette=None, colors=8).convert("RGB").convert("P", palette=Image.WEB).histogram()
           for f in foto]
    dist = lambda i, j: sum(abs(a - b) for a, b in zip(ist[i], ist[j]))
    coppie = [(i, j) for i in range(len(foto)) for j in range(i)]
    coppia = list(min(coppie, key=lambda c: dist(*c)))
    rng.shuffle(coppia)
    return coppia + [i for i in range(len(foto)) if i not in coppia]


def tavola(foto: list[Image.Image], ritaglio: Image.Image) -> Image.Image:
    """Particolare in alto, quattro foto numerate sotto."""
    L, G, T = 1800, 24, 864
    fondo, chiaro = (18, 20, 26), (240, 240, 240)
    celle = [ImageOps.contain(f, (T, T), Image.LANCZOS) for f in foto]
    righe = [max(celle[0].height, celle[1].height), max(celle[2].height, celle[3].height)]
    alto = 760
    H = 90 + alto + G + sum(righe) + 3 * G
    out = Image.new("RGB", (L, H), fondo)
    d = ImageDraw.Draw(out)
    d.text((L // 2, 46), "DA QUALE FOTO VIENE?", font=carattere(48), fill=chiaro, anchor="mm")
    rit = ritaglio.resize((alto, alto), Image.LANCZOS)
    out.paste(rit, ((L - alto) // 2, 90))
    d.rectangle(((L - alto) // 2 - 4, 86, (L + alto) // 2 + 3, 93 + alto), outline=(255, 196, 0), width=4)
    y = 90 + alto + 2 * G
    for i, c in enumerate(celle):
        col, riga = i % 2, i // 2
        cy = y + (0 if riga == 0 else righe[0] + G)
        cx = G + col * (T + G) + (T - c.width) // 2
        cy += (righe[riga] - c.height) // 2
        out.paste(c, (cx, cy))
        d.ellipse((cx + 14, cy + 14, cx + 98, cy + 98), fill=(255, 196, 0))
        d.text((cx + 56, cy + 56), str(i + 1), font=carattere(58), fill=(0, 0, 0), anchor="mm")
    return out


# -------------------------------------------------------------------- Groq

def groq(sistema: str, dati: dict[str, Any], impegno: str = "low") -> dict[str, Any]:
    for tentativo in range(4):
        r = riprova(
            requests.post,
            GROQ_ENDPOINT,
            headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
            json={
                "model": os.environ.get("GROQ_MODEL", DEFAULT_GROQ_MODEL),
                "temperature": 0,
                "reasoning_effort": impegno,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": sistema},
                    {"role": "user", "content": json.dumps(dati, ensure_ascii=False)},
                ],
            },
            timeout=60,
        )
        if r.status_code != 429 or tentativo == 3:
            break
        # limite al minuto del piano gratuito: attende e riprova
        try:
            attesa = float(r.headers.get("retry-after", 20))
        except ValueError:
            attesa = 20.0
        time.sleep(min(attesa, 65) + 1)
    r.raise_for_status()
    return json.loads(r.json()["choices"][0]["message"]["content"])


PROMPT_TITOLO = """Sei un redattore scientifico italiano di astronomia e astronautica.
Ricevi titolo e testo inglese di una foto astronomica. Rendi in italiano SOLO il titolo.
Regole:
- Leggi il testo per capire che cosa mostra la foto, poi usa il termine tecnico italiano in uso, mai il calco parola per parola.
- Esempi: "moonship", "lunar module" = "modulo lunare"; "spacewalk" = "attività extraveicolare"; "lander" = "lander"; "rover" = "rover"; "sun pillar" = "pilastro solare"; "dust devil" = "diavolo di sabbia"; "star forming region" = "regione di formazione stellare"; "dark nebula" = "nebulosa oscura"; "tidal tail" = "coda mareale"; "Iapetus" = "Giapeto"; "Tarantula Nebula" = "nebulosa Tarantola"; "Tadpole Galaxy" = "galassia Girino"; "Helix Nebula" = "nebulosa Elica"; "infrared X" = "X nell'infrarosso".
- Traduci i nomi propri che hanno una forma italiana consolidata (satelliti, nebulose, galassie, costellazioni).
- Se il titolo contiene un gioco di parole intraducibile, scrivi un titolo descrittivo e sobrio di ciò che la foto mostra.
- Maiuscole all'italiana: solo la prima parola e i nomi propri. Lascia invariate le sigle di catalogo e i nomi di missioni.
- Rileggi: il titolo deve suonare naturale a un astronomo italiano.
Rispondi in JSON: {"it": "..."}"""


def elisioni(t: str) -> str:
    """Rete di sicurezza: «il ammasso» diventa «l'ammasso», «del ammasso» «dell'ammasso»."""
    t = re.sub(r"\b([Ii])l (?=[aeiouàèéìòùAEIOUÈ])", lambda m: "L'" if m[1] == "I" else "l'", t)
    return re.sub(r"\b([Dd]e|[Aa]|[Dd]a|[Nn]e|[Ss]u)l (?=[aeiouàèéìòùAEIOUÈ])", r"\1ll'", t)


def titolo_it(titolo: str, testo: str) -> str:
    try:
        t = groq(PROMPT_TITOLO, {"titolo": titolo, "testo": testo}, "medium")["it"]
        return elisioni(str(t).strip().rstrip(".")) or titolo
    except Exception as exc:
        print(f"Titolo non tradotto: {type(exc).__name__}", file=sys.stderr)
        return titolo


# ------------------------------------------------------------ luce fossile

def distanze(testo: str) -> list[tuple[float, str]]:
    out = []
    for rx in RE_DISTANZA:
        for m in rx.finditer(testo):
            anni = float(m[1].replace(",", "")) * MOLT[(m[2] or "").lower()]
            out.append((anni, m[0]))
    return out


def epoca(anni: float) -> int | None:
    """Indice dell'epoca, solo se regge anche un errore del 10% sulla distanza."""
    for i, (da, a, *_) in enumerate(EPOCHE):
        if da <= anni * 0.9 and anni * 1.1 <= a:
            return i
    return None


def anni_it(anni: float) -> str:
    if anni >= 1e6:
        n = f"{anni / 1e6:.2f}".rstrip("0").rstrip(".").replace(".", ",")
        return f"{n} milion{'e' if n == '1' else 'i'} di anni"
    return f"{anni:,.0f}".replace(",", ".") + " anni"


def chiave(nome: str) -> str:
    return re.sub(r"[^a-z0-9]", "", nome.lower())


def crea_luce(voci: list[dict[str, str]], stato: dict[str, Any], rng: random.Random) -> dict[str, Any] | None:
    for v in voci:
        cand = distanze(v["testo"])
        if len({a for a, _ in cand}) != 1:  # nessuna distanza, o più d'una: ambiguo
            continue
        if epoca(cand[0][0]) in (None, stato.get("ultima_epoca")):
            continue
        anni, frase = cand[0]
        r = groq(
            "Ricevi titolo e testo inglese di una foto astronomica e una frase del testo che indica una distanza. "
            "Stabilisci a quale oggetto celeste si riferisce la distanza e se quell'oggetto è il soggetto principale "
            "della foto. Rispondi in JSON: {\"oggetto_en\": nome copiato alla lettera dal testo, "
            "\"alias\": [altri nomi o sigle di catalogo dello stesso oggetto], "
            "\"oggetto_it\": nome italiano con articolo determinativo minuscolo e forma consolidata in italiano, mai inglese (es. \"la galassia di Andromeda\", \"la nebulosa Tarantola\"), "
            "\"soggetto_principale\": true|false}",
            {"titolo": v["titolo"], "testo": v["testo"], "frase": frase},
        )
        en, it = str(r.get("oggetto_en", "")).strip(), str(r.get("oggetto_it", "")).strip()
        if r.get("soggetto_principale") is not True or not en or not it or len(it) > 80:
            continue
        if en.lower() not in (v["titolo"] + " " + v["testo"]).lower():
            continue
        nomi = {chiave(n) for n in [en, *map(str, r.get("alias") or [])]} - {""}
        if nomi & set(stato["oggetti"]):
            continue
        img = apri_foto(v)
        if img is None or gia_vista(impronta(img), stato["impronte"]):
            continue
        k = epoca(anni)
        # distrattori distanti almeno un fattore 3 dal valore vero
        altri = [i for i, (da, a, *_) in enumerate(EPOCHE)
                 if i != k and (anni < da / 3 or anni > a * 3)]
        vicini = sorted(altri, key=lambda i: abs(math.log(math.sqrt(EPOCHE[i][0] * EPOCHE[i][1]) / anni)))[:5]
        opz = sorted([k, *rng.sample(vicini, 3)])
        cred = f"\nCrediti: {html.escape(v['crediti'][:300])}" if v["crediti"] else ""
        return {
            "tipo": "luce",
            "foto": jpeg(img),
            "didascalia": f"<b>Luce fossile</b>\nNella foto: {html.escape(it)}.{cred}"
                          f'\n\n<a href="{html.escape(v["link"], quote=True)}">Pagina originale NASA APOD</a>',
            "domanda": f"La luce che vedi è partita circa {anni_it(anni)} fa. Che cosa c'era allora sulla Terra?",
            "opzioni": [EPOCHE[i][2] for i in opz],
            "giusta": opz.index(k),
            "spiegazione": EPOCHE[k][3],
            "impronte": [impronta(img)],
            "oggetti": sorted(nomi),
            "epoca": k,
            "esito": {
                "testo": f"La luce ha viaggiato circa {anni_it(anni)}. {EPOCHE[k][3]}",
                "link": v["link"],
            },
        }
    return None


# --------------------------------------------------------------- dettaglio

def crea_dettaglio(voci: list[dict[str, str]], stato: dict[str, Any], rng: random.Random) -> dict[str, Any] | None:
    scelte: list[tuple[dict[str, str], Image.Image, str]] = []
    for v in voci:
        img = apri_foto(v)
        if img is None:
            continue
        h = impronta(img)
        if gia_vista(h, stato["impronte"] + [s[2] for s in scelte]):
            continue
        scelte.append((v, img, h))
    if len(scelte) < 4:
        return None
    scelte = rng.sample(scelte, 4)
    for g in ordine_difficolta([s[1] for s in scelte], rng):
        box = scegli_ritaglio(scelte[g][1], rng)
        if box:
            break
    else:
        return None
    v, img, _ = scelte[g]
    segnata = img.copy()
    ImageDraw.Draw(segnata).rectangle(box, outline=(255, 196, 0), width=max(4, min(img.size) // 160))
    cred = "\n".join(f"{i + 1}. {html.escape(s[0]['crediti'][:120] or 'NASA')}" for i, s in enumerate(scelte))
    titolo = titolo_it(v["titolo"], v["testo"])
    return {
        "tipo": "dettaglio",
        "foto": jpeg(tavola([s[1] for s in scelte], img.crop(box))),
        "didascalia": f"<b>Il dettaglio</b>\nIn alto un particolare, sotto quattro foto.\nCrediti:\n{cred}",
        "domanda": "Da quale foto viene il particolare in alto?",
        "opzioni": [f"Foto {i}" for i in range(1, 5)],
        "giusta": g,
        "spiegazione": f"È la foto {g + 1}: {titolo}"[:200],
        "impronte": [s[2] for s in scelte],
        "oggetti": [],
        "foto_esito": jpeg(segnata),
        "esito": {"testo": f"È la foto {g + 1}: {titolo}.", "link": v["link"],
                  "data": v["data"], "box": [b / s for b, s in zip(box, img.size * 2)], "url": v["foto"]},
    }


# ------------------------------------------------------------------- stato

def leggi_stato(percorso: Path) -> dict[str, Any]:
    if percorso.exists():
        return json.loads(percorso.read_text(encoding="utf-8"))
    return {"prossima_settimana": INIZIO_ARCHIVIO.isoformat(), "ultimo_tipo": "", "ultimo_giorno": "",
            "sospeso": False, "impronte": [], "oggetti": [], "aperti": [], "votanti": []}


def crea_quiz(tipo: str, stato: dict[str, Any], insisti: bool) -> dict[str, Any]:
    """Avanza nell'archivio finché trova una settimana adatta."""
    rng = random.Random()
    cur = date.fromisoformat(stato["prossima_settimana"])
    for _ in range(10):
        voci = settimana(cur)
        cur += timedelta(days=7)
        q = None
        if tipo == "luce":
            q = crea_luce(voci, stato, rng)
        if q is None and (tipo == "dettaglio" or not insisti):
            q = crea_dettaglio(voci, stato, rng)
        if q:
            stato["prossima_settimana"] = cur.isoformat()
            return q
    raise RuntimeError("Nessuna settimana adatta in dieci tentativi.")


# ---------------------------------------------------------------- Telegram

def trova_gruppo(token: str, prova: bool) -> str:
    """Riconosce il gruppo dal nome. Il registro è pubblico: non stampa nomi."""
    ids = [c.strip() for c in os.environ["TELEGRAM_CHAT_ID"].split(",") if c.strip()]
    nomi = {c: chiave(riprova(tg_call, token, "getChat", {"chat_id": c})["result"].get("title", "")) for c in ids}
    principali = [c for c, n in nomi.items() if GRUPPO_PRINCIPALE in n]
    if len(principali) != 1:
        raise RuntimeError(f"Gruppo principale non riconosciuto ({len(principali)} corrispondenze): non invio nulla.")
    if not prova:
        return principali[0]
    altri = [c for c in ids if c != principali[0]]
    if len(altri) != 1:
        raise RuntimeError(f"Gruppo di prova ambiguo ({len(altri)} candidati): non invio nulla.")
    membri = riprova(tg_call, token, "getChatMemberCount", {"chat_id": altri[0]})["result"]
    if membri > MAX_MEMBRI_PROVA:
        raise RuntimeError(f"Il gruppo di prova ha {membri} membri: non invio nulla.")
    print(f"Gruppo di prova riconosciuto: {membri} membri, bot compreso.")
    return altri[0]


def manda_quiz(token: str, chat: str, q: dict[str, Any], stato: dict[str, Any]) -> None:
    foto = tg_call(token, "sendPhoto", {"chat_id": chat, "caption": q["didascalia"], "parse_mode": "HTML"},
                   files={"photo": ("quiz.jpg", q["foto"], "image/jpeg")})["result"]["message_id"]
    try:
        poll = tg_call(token, "sendPoll", {
            "chat_id": chat, "question": q["domanda"],
            "options": [{"text": o} for o in q["opzioni"]],
            "type": "quiz", "is_anonymous": True, "correct_option_ids": [q["giusta"]],
            "explanation": q["spiegazione"],
        })["result"]
    except Exception:
        tg_call(token, "deleteMessage", {"chat_id": chat, "message_id": foto})
        raise
    adesso = datetime.now(ZoneInfo("Europe/Rome"))
    stato["aperti"].append({"messaggio": poll["message_id"], "tipo": q["tipo"], "opzioni": q["opzioni"],
                            "giusta": q["giusta"], "inviato": adesso.isoformat(timespec="minutes"), **q["esito"]})
    stato["impronte"] += q["impronte"]
    stato["oggetti"] += q["oggetti"]
    if "epoca" in q:
        stato["ultima_epoca"] = q["epoca"]
    stato["ultimo_tipo"], stato["ultimo_giorno"] = q["tipo"], adesso.date().isoformat()
    print(f"Quiz «{q['tipo']}» pubblicato.")


def testo_esito(a: dict[str, Any]) -> str:
    """Solo la soluzione: voti e percentuali si leggono già nel sondaggio chiuso."""
    return "\n\n".join([
        "<b>Soluzione del quiz</b>",
        html.escape(a["testo"]),
        f'<a href="{html.escape(a["link"], quote=True)}">Pagina originale NASA APOD</a>',
    ])


def manda_esiti(token: str, chat: str, stato: dict[str, Any]) -> None:
    for a in list(stato["aperti"]):
        if "voti" not in a:  # stopPoll riesce una volta sola: il risultato si salva
            p = tg_call(token, "stopPoll", {"chat_id": chat, "message_id": a["messaggio"]})["result"]
            a["voti"] = [o["voter_count"] for o in p["options"]]
        if a["tipo"] == "luce":  # risposta e spiegazione si leggono già dopo il voto
            stato["votanti"].append(sum(a["voti"]))
            stato["aperti"].remove(a)
            print(f"Quiz «luce» chiuso senza messaggi: {sum(a['voti'])} voti.")
            continue
        base = {"chat_id": chat, "parse_mode": "HTML",
                "reply_parameters": {"message_id": a["messaggio"], "allow_sending_without_reply": True}}
        testo = testo_esito(a)
        inviato = False
        if a["tipo"] == "dettaglio":
            img = apri_foto({"tipo": "image", "foto": a["url"], "data": a["data"]})
            if img:
                box = [b * s for b, s in zip(a["box"], img.size * 2)]
                ImageDraw.Draw(img).rectangle(box, outline=(255, 196, 0), width=max(4, min(img.size) // 160))
                try:
                    tg_call(token, "sendPhoto", {**base, "caption": testo,
                                                "reply_parameters": json.dumps(base["reply_parameters"])},
                            files={"photo": ("esito.jpg", jpeg(img), "image/jpeg")})
                    inviato = True
                except RuntimeError as exc:
                    print(f"Foto dell'esito non inviata: {exc}", file=sys.stderr)
        if not inviato:
            tg_call(token, "sendMessage", {**base, "text": testo, "link_preview_options": {"is_disabled": True}})
        stato["votanti"].append(sum(a["voti"]))
        stato["aperti"].remove(a)
        print(f"Esito «{a['tipo']}» pubblicato: {sum(a['voti'])} voti.")


# ------------------------------------------------------------------- avvio

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("azione", choices=["auto", "esito", "dettaglio", "luce", "simula"])
    ap.add_argument("--prova", action="store_true", help="gruppo di prova invece di quello principale")
    args = ap.parse_args()
    percorso = Path("quiz_stato_prova.json" if args.prova else "quiz_stato.json")
    stato = leggi_stato(percorso)
    token = os.environ["TELEGRAM_BOT_TOKEN"]

    if args.azione == "simula":  # costruisce i quiz senza inviare nulla
        trova_gruppo(token, True)
        for v in settimana(INIZIO_ARCHIVIO + timedelta(days=7))[:5]:
            print("TITOLO", v["titolo"], "=>", titolo_it(v["titolo"], v["testo"]))
        for tipo in ("dettaglio", "luce"):
            q = crea_quiz(tipo, leggi_stato(Path("/inesistente")), True)
            Path("simulazione").mkdir(exist_ok=True)
            Path(f"simulazione/{tipo}.jpg").write_bytes(q["foto"])
            print(json.dumps({k: q[k] for k in ("didascalia", "domanda", "opzioni", "giusta", "spiegazione", "esito")},
                             ensure_ascii=False, indent=1))
        return

    config = json.loads(Path("quiz_config.json").read_text())
    oggi = datetime.now(ZoneInfo("Europe/Rome")).date().isoformat()
    if not args.prova and (not config["attivo"] or oggi < config["dal"]):
        print("Quiz non ancora attivi nel gruppo principale: salto.")
        return

    fai_esito, tipo = True, args.azione
    if args.azione == "auto":  # domenica il quiz, lunedì la soluzione, dalle 10 in poi
        ora = datetime.now(ZoneInfo("Europe/Rome"))
        if ora.hour < 10 or ora.weekday() not in (0, 6):
            return
        tipo = "esito"
        if ora.weekday() == 6:
            if stato["ultimo_giorno"] == ora.date().isoformat() or stato["sospeso"]:
                return
            ultimi = stato["votanti"][-SETTIMANE_SOGLIA:]
            if len(ultimi) == SETTIMANE_SOGLIA and max(ultimi) < SOGLIA_VOTANTI:
                stato["sospeso"] = True
                percorso.write_text(json.dumps(stato, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
                # avviso solo nel gruppo di prova: decide Micro se riprendere
                tg_call(token, "sendMessage", {"chat_id": trova_gruppo(token, True), "text":
                        f"Quiz sospesi nel gruppo principale: negli ultimi {SETTIMANE_SOGLIA} quiz i votanti "
                        f"sono stati {', '.join(map(str, ultimi))}, sempre meno di {SOGLIA_VOTANTI}."})
                print("Pochi votanti per sei quiz: rubrica sospesa.")
                return
            tipo = "luce" if stato["ultimo_tipo"] == "dettaglio" else "dettaglio"
        elif not stato["aperti"]:
            return

    chat = trova_gruppo(token, args.prova)
    try:
        if fai_esito:
            manda_esiti(token, chat, stato)
        if tipo != "esito":
            manda_quiz(token, chat, crea_quiz(tipo, stato, insisti=args.prova), stato)
    finally:
        percorso.write_text(json.dumps(stato, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
