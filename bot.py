#!/usr/bin/env python3
"""Cacciatore di errori di prezzo: legge canali Telegram pubblici e feed RSS,
filtra i prezzi assurdi e avvisa su Telegram. Non serve installare nulla."""
import html, json, os, re, sys, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# ============ IMPOSTAZIONI (modifica solo qui) ============
CANALI = ["erroridiprezzo", "errori_di_prezzo", "prezzitech"]
FEED = ["https://www.mydealz.de/rss/hot", "https://www.dealabs.com/rss/hot"]
SCONTO_MINIMO = 80        # avvisa da questo sconto in su (%)
SCONTO_ERRORE = 90        # da qui in su: probabile errore di prezzo
PREZZO_PIENO_MINIMO = 40  # ignora le cose che valgono meno (euro)
PREZZO_ASSURDO = 15       # un frigo, una TV, un iPhone sotto questa cifra = errore
ORE_MASSIME = 3           # ignora i post piu' vecchi
# ==========================================================

GROSSI = (r"frigorifer\w*|lavatric\w*|lavastovigli\w*|asciugatric\w*|congelator\w*|"
          r"condizionator\w*|climatizzator\w*|forno|smart tv|televisor\w*|notebook|laptop|"
          r"iphone|ipad|macbook|playstation 5|ps5|xbox series|nintendo switch|dyson|"
          r"robot aspirapolvere|kühlschrank|waschmaschine|geschirrspüler|trockner|fernseher|"
          r"réfrigérateur|lave-linge|lave-vaisselle|sèche-linge|téléviseur")
ACCESSORI = (r"cover|custodi\w*|cav[oi]|pellicol\w*|vetro temperato|filtr[oi]|telecomand\w*|"
             r"support[oi]|staff[ae]|ricamb\w*|sacchett\w*|adattator\w*|caricator\w*|gioco|"
             r"detersiv\w*|pastigli\w*|capsul\w*|organizer|teglia|guanti|pulitor\w*|"
             r"al mese|mensil\w*|hülle|kabel|halterung|monatlich|mtl|tarif|vertrag|"
             r"coque|câble|forfait|par mois|abo\w*")
PAROLE_ERRORE = r"errore di prezzo|preisfehler|erreur de prix|price error"
FINITA = r"offerta (terminata|scaduta)|prezzo aumentato|scadut[ao]|abgelaufen|expiré"
PRIMA = r"invece di|anzich[eéè]'?|prezzo consigliato|listino|prima|statt|uvp|au lieu de"

NUM = r"(\d{1,3}(?:[. ]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
PREZZO = re.compile(rf"(?:€|eur\b)\s*{NUM}(?!\d)|(?<![\d.,]){NUM}\s*(?:€|euro?\b)", re.I)
UA = {"User-Agent": "Mozilla/5.0 (avvisi offerte, uso personale)"}
STATO = os.environ.get("STATO", "visti.json")


def numero(s):
    s = s.replace(" ", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    return float(s)


def prezzi(testo):
    """(prezzo attuale, prezzo pieno, sconto %) - None dove non si capisce."""
    ora = pieno = None
    for m in PREZZO.finditer(testo):
        v = numero(m.group(1) or m.group(2))
        contesto = testo[max(0, m.start() - 25):m.start()]
        if re.search(rf"\b(?:{PRIMA})\W*$", contesto, re.I):
            pieno = pieno or v
        elif ora is None and not re.search(
                r"(sconto|coupon|buono|spedizione|versand|livraison)( di)?\W*$", contesto, re.I):
            ora = v
    if ora is not None and pieno and pieno > ora:
        return ora, pieno, round((1 - ora / pieno) * 100)
    m = re.search(r"(?:-\s?|sconto\W{0,5})(\d{2})\s?%", testo, re.I)
    return ora, pieno, int(m.group(1)) if m else None


def valuta(o):
    """Ritorna (livello, motivo) oppure None."""
    t = o["testo"]
    if re.search(FINITA, t, re.I):
        return None
    ora, pieno, sconto = prezzi(t)
    if o.get("prezzo") is not None:
        ora = o["prezzo"]
        sconto = round((1 - ora / pieno) * 100) if pieno and pieno > ora else sconto
    o.update(ora=ora, pieno=pieno, sconto=sconto)
    titolo = o["titolo"]
    if (ora is not None and 0 < ora < PREZZO_ASSURDO
            and re.search(rf"\b(?:{GROSSI})\b", titolo, re.I)
            and not re.search(rf"\b(?:{ACCESSORI})\b", t, re.I)):
        return "🔴 PROBABILE ERRORE", "prodotto costoso a prezzo assurdo"
    # nei canali Telegram "errore di prezzo" e' spesso solo pubblicita'
    if o["fonte"].startswith("http") and re.search(PAROLE_ERRORE, t, re.I):
        return "🔴 PROBABILE ERRORE", "segnalato come errore di prezzo"
    if sconto and sconto >= SCONTO_MINIMO:
        if pieno is not None and pieno < PREZZO_PIENO_MINIMO:
            return None
        if pieno is None and (ora is None or ora / (1 - min(sconto, 99) / 100) < PREZZO_PIENO_MINIMO):
            return None
        return ("🔴 PROBABILE ERRORE" if sconto >= SCONTO_ERRORE else "🟡 SCONTO FORTE",
                f"sconto {sconto}%")
    return None


def scarica(url, dati=None):
    corpo = urllib.parse.urlencode(dati).encode() if dati else None
    with urllib.request.urlopen(urllib.request.Request(url, corpo, UA), timeout=25) as r:
        return r.read()


def pulisci(h):
    h = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", h)
    h = html.unescape(re.sub(r"<[^>]+>", "", h)).replace("\xa0", " ").replace("\u202f", " ")
    return re.sub(r"\n\s*\n+", "\n", h).strip()


def leggi_telegram(pagina, canale):
    pezzi = re.split(r'data-post="([^"]+)"', pagina)
    for ident, blocco in zip(pezzi[1::2], pezzi[2::2]):
        m = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blocco, re.S)
        d = re.search(r'<time[^>]*datetime="([^"]+)"', blocco)
        if not m or not d:
            continue
        testo = pulisci(re.sub(r"<(?:s|del|strike)>", " invece di ", m.group(1)))  # prezzo barrato
        righe = [r for r in testo.split("\n") if len(re.findall(r"[^\W\d_]", r)) > 7]
        righe = [r for r in righe if not re.search(r"invece di|€|sconto", r, re.I)] or righe
        link = [html.unescape(u) for u in re.findall(r'href="(https?://[^"]+)"', blocco)
                if not re.match(r"https?://(t|telegram)\.(me|org)/", u)]
        yield dict(id=ident, fonte="@" + canale, testo=testo,
                   titolo=max(righe[:3], key=len) if righe else testo[:120],
                   link=link[0] if link else "https://t.me/" + ident,
                   data=datetime.fromisoformat(d.group(1)))


def leggi_rss(xml, url):
    for it in ET.fromstring(xml).iter("item"):
        titolo = re.sub(r"^-?\d+° - ", "", it.findtext("title") or "")
        prezzo = None
        for figlio in it:
            if figlio.tag.endswith("merchant") and figlio.get("price"):
                m = PREZZO.search(figlio.get("price").replace("\xa0", " "))
                prezzo = numero(m.group(1) or m.group(2)) if m else None
        yield dict(id=it.findtext("guid") or it.findtext("link"), fonte=url, titolo=titolo,
                   testo=titolo + "\n" + pulisci(it.findtext("description") or ""),
                   prezzo=prezzo, link=it.findtext("link"),
                   data=parsedate_to_datetime(it.findtext("pubDate")))


def telegram(metodo, **dati):
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN'].strip()}/{metodo}"
    try:
        return json.loads(scarica(url, dati))["result"]
    except urllib.error.HTTPError as e:   # non stampare mai l'URL: contiene il token
        motivo = json.loads(e.read() or b"{}").get("description", e.code)
        raise RuntimeError(f"Telegram ha risposto: {motivo}") from None


def euro(v):
    return "?" if v is None else f"{v:.2f} €".replace(".", ",")


def messaggio(o, livello, motivo):
    prima = f" invece di {euro(o['pieno'])}" if o["pieno"] else ""
    fonte = o["fonte"] if o["fonte"][0] == "@" else urllib.parse.urlparse(o["fonte"]).netloc
    return (f"{livello}\n{o['titolo'][:200]}\n\n💶 {euro(o['ora'])}{prima}\n"
            f"📌 {motivo} - {fonte}\n\n{o['link']}")


def giro(invia):
    try:
        with open(STATO, encoding="utf-8") as f:
            visti = json.load(f)
    except (FileNotFoundError, ValueError):
        visti = {}
        invia("✅ Bot acceso. Ti scrivo appena trovo un prezzo assurdo.")
    offerte, rotte = [], 0
    for nome, url, leggi in ([(c, f"https://t.me/s/{c}", leggi_telegram) for c in CANALI]
                             + [(u, u, leggi_rss) for u in FEED]):
        try:
            dati = scarica(url)
            trovate = list(leggi(dati.decode("utf-8", "replace") if leggi is leggi_telegram
                                 else dati, nome))
            print(f"{nome}: {len(trovate)} post letti")
            offerte += trovate
        except Exception as e:
            rotte += 1
            print(f"{nome}: non leggibile ({e})")
    ora = datetime.now(timezone.utc)
    inviate = 0
    for o in offerte:
        chiave_titolo = re.sub(r"\W+", "", o["titolo"].lower())[:60]
        if o["id"] in visti or (ora - o["data"]).total_seconds() > ORE_MASSIME * 3600:
            continue
        esito = valuta(o)
        if esito and chiave_titolo not in visti:
            invia(messaggio(o, *esito))
            inviate += 1
            visti[chiave_titolo] = time.time()
        visti[o["id"]] = time.time()
    limite = time.time() - 3 * 86400
    with open(STATO, "w", encoding="utf-8") as f:
        json.dump({k: v for k, v in visti.items() if v > limite}, f)
    print(f"Avvisi inviati: {inviate}")
    if rotte == len(CANALI) + len(FEED):
        raise RuntimeError("Nessuna fonte leggibile")


def main():
    if "--prova" in sys.argv:            # stampa a schermo invece di inviare
        return giro(lambda t: print("-" * 40 + "\n" + t))
    if not os.environ.get("TELEGRAM_TOKEN"):
        return print("TELEGRAM_TOKEN non ancora impostato: non faccio nulla.")
    chat = os.environ.get("CHAT_ID", "").strip()
    if not chat:
        # primo avvio: il bot risponde a chi gli ha scritto con il suo CHAT_ID
        novita = telegram("getUpdates")
        for i in {u["message"]["chat"]["id"] for u in novita if "message" in u}:
            telegram("sendMessage", chat_id=i, text=f"Il tuo CHAT_ID è: {i}")
        if novita:   # segna come letti, cosi' non risponde due volte
            telegram("getUpdates", offset=novita[-1]["update_id"] + 1)
        return print("CHAT_ID non ancora impostato: scrivi 'ciao' al bot per riceverlo.")
    invia = lambda t: (telegram("sendMessage", chat_id=chat, text=t), time.sleep(1))
    giro(invia)


if __name__ == "__main__":
    main()
