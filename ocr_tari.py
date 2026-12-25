"""OCR delle pagine scansionate delle delibere TARI.

Più robusto della semplice lettura riga per riga:
- raddrizza le pagine girate (tabelle stampate in orizzontale) con il rilevamento dell'orientamento;
- toglie le linee delle tabelle, che confondono l'OCR;
- ricostruisce le tabelle dalle posizioni delle parole (righe per altezza, colonne per allineamento
  dei numeri), così le tabelle a più colonne (fissa, variabile, totale, Ka/Kb, Kc/Kd) restano tabelle;
- sceglie le pagine da leggere bene con una prima lettura veloce a bassa risoluzione, così anche
  le tabelle in fondo a documenti lunghi vengono trovate.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

_RE_PAROLE_TARIFFE = re.compile(
    r"component|quota\s*fiss|quota\s*variab|fissa|variabil|€\s*/\s*m|domestic|categori|\bk[abcd]\b|tariff",
    flags=re.IGNORECASE,
)
_RE_NUM = re.compile(r"^€?\d{1,5}(?:[.,]\d+)*€?$")
_RE_DEC = re.compile(r"^€?\d{1,5}(?:\.\d{3})*,\d+€?$|^€?\d{1,3}\.\d{2,}€?$")
_SPORCO = "|[]{}!;‘’`“”_—–"


def orientamento(img) -> Tuple[int, float]:
    """Rotazione suggerita da Tesseract (0/90/180/270) e sua fiducia."""
    import pytesseract
    try:
        osd = pytesseract.image_to_osd(img, config="--psm 0 -c min_characters_to_try=20")
        return (int(re.search(r"Rotate:\s*(\d+)", osd).group(1)),
                float(re.search(r"Orientation confidence:\s*([\d.]+)", osd).group(1)))
    except Exception:
        return 0, 0.0


def _ruota(img, gradi: Optional[int] = None):
    """Raddrizza la pagina girata (tabelle stampate in orizzontale)."""
    if gradi is None:
        gradi, fiducia = orientamento(img)
        if fiducia < 1.0:
            gradi = 0
    return img.rotate(-gradi, expand=True) if gradi else img


def _sembra_girata(img) -> bool:
    """Pagina con il testo in verticale (tabella stampata in orizzontale): le righe di testo creano
    alternanze nette pieno/vuoto lungo le colonne invece che lungo le righe."""
    import cv2
    import numpy as np

    g = np.array(img.convert("L"))
    b = cv2.threshold(g, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1].astype(float)

    def nitidezza(profilo) -> float:
        return float(np.mean(np.abs(np.diff(profilo)))) / (float(profilo.mean()) + 1e-9)

    return nitidezza(b.sum(axis=1)) < 0.7 * nitidezza(b.sum(axis=0))


def lettura_rapida(img) -> Tuple[int, int]:
    """Prima lettura a bassa risoluzione: (punteggio, rotazione). Le pagine girate si leggono nei due
    versi possibili (90 e 270 gradi) e si tiene quello che dà testo sensato."""
    import pytesseract

    def leggi(gradi: int) -> int:
        pagina = img.rotate(-gradi, expand=True) if gradi else img
        return punteggio(pytesseract.image_to_string(pagina, lang="ita", config="--psm 3"))

    if _sembra_girata(img):
        return max((leggi(90), 90), (leggi(270), 270))
    dritta = leggi(0)
    if dritta >= 3:
        return dritta, 0
    # pagina che dritta non dà quasi nulla (tabelle rade girate non riconosciute): si prova nei due versi
    return max((dritta, 0), (leggi(90), 90), (leggi(270), 270))


def raddrizza_inclinazione(img):
    """Corregge le scansioni storte di qualche grado: cerca l'angolo (fino a 5 gradi) che rende più
    nette le righe di testo (profilo orizzontale con la varianza massima)."""
    import cv2
    import numpy as np

    g = np.array(img.convert("L"))
    piccola = cv2.resize(g, (g.shape[1] // 4, g.shape[0] // 4), interpolation=cv2.INTER_AREA)
    b = cv2.threshold(piccola, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    h, w = b.shape
    centro = (w / 2, h / 2)

    def nitidezza(angolo: float) -> float:
        m = cv2.getRotationMatrix2D(centro, angolo, 1.0)
        r = cv2.warpAffine(b, m, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        return float(np.var(r.sum(axis=1)))

    migliore = max((a / 10 for a in range(-50, 51, 5)), key=nitidezza)
    fine = max((migliore + a / 10 for a in range(-4, 5)), key=nitidezza)
    if abs(fine) < 0.15:
        return img
    return img.rotate(fine, resample=3, expand=False, fillcolor="white")


def _togli_linee(img, retinata: bool = False):
    """Bianco e nero e rimozione delle linee orizzontali e verticali delle tabelle.

    retinata=True per le celle con lo sfondo grigio a puntini (retino): l'immagine viene sfocata
    perché i puntini diventino un grigio uniforme, poi si tiene solo il nero del testo."""
    import cv2
    import numpy as np
    from PIL import Image

    g = np.array(img.convert("L"))
    if retinata:
        sfocata = cv2.GaussianBlur(g, (0, 0), 1.5)
        soglia = min(cv2.threshold(sfocata, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0], 130)
        b = ((sfocata < soglia) * 255).astype(np.uint8)
    else:
        b = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    lung_o = max(40, g.shape[1] // 30)
    lung_v = max(40, g.shape[0] // 30)
    h = cv2.morphologyEx(b, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (lung_o, 1)))
    v = cv2.morphologyEx(b, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, lung_v)))
    b = cv2.subtract(b, cv2.bitwise_or(h, v))
    return Image.fromarray(255 - b)


def _parole(img) -> List[Dict[str, Any]]:
    import pytesseract

    d = pytesseract.image_to_data(img, lang="ita", config="--psm 11", output_type=pytesseract.Output.DICT)
    parole = []
    for i, t in enumerate(d["text"]):
        t = (t or "").strip().strip(_SPORCO)
        # "2,070)" "0,79." "1,505," -> numero pulito
        if re.match(r"^€?\d", t):
            t = t.rstrip(").:,'/")
        t = t.lstrip(":'.,‘(") if re.match(r"^[:'.,‘(]+\d", t) else t
        if not t:
            continue
        parole.append({"t": t, "x0": d["left"][i], "x1": d["left"][i] + d["width"][i],
                       "y": d["top"][i] + d["height"][i] / 2, "h": d["height"][i]})
    return parole


def _righe(parole: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    if not parole:
        return []
    altezze = sorted(p["h"] for p in parole)
    hmed = altezze[len(altezze) // 2] or 10
    righe: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    ymed = 0.0
    for p in sorted(parole, key=lambda p: p["y"]):
        if cur and abs(p["y"] - ymed) > hmed * 0.6:
            righe.append(sorted(cur, key=lambda q: q["x0"]))
            cur = []
        cur.append(p)
        ymed = sum(q["y"] for q in cur) / len(cur)
    if cur:
        righe.append(sorted(cur, key=lambda q: q["x0"]))
    return righe


def _testo_righe(righe: List[List[Dict[str, Any]]]) -> str:
    return "\n".join(" ".join(p["t"] for p in r) for r in righe)


def _numeri_decimali(riga: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [p for p in riga if _RE_DEC.match(p["t"])]


def _blocchi(righe: List[List[Dict[str, Any]]]) -> List[Tuple[int, int]]:
    """Intervalli [inizio, fine) di righe consecutive con almeno due numeri decimali (al più una riga vuota in mezzo)."""
    blocchi: List[Tuple[int, int]] = []
    inizio: Optional[int] = None
    ultima = -10
    for i, r in enumerate(righe):
        n = len(_numeri_decimali(r))
        # un blocco inizia con una riga di almeno due numeri; prosegue anche con righe da un numero
        # (righe in parte illeggibili), con al più tre righe senza numeri in mezzo
        if n >= 2 or (n == 1 and inizio is not None and i - ultima <= 4):
            if inizio is None or i - ultima > 4:
                if inizio is not None:
                    blocchi.append((inizio, ultima + 1))
                inizio = i
            ultima = i
    if inizio is not None:
        blocchi.append((inizio, ultima + 1))
    return [(a, b) for a, b in blocchi if b - a >= 2]


def _colonne(righe: List[List[Dict[str, Any]]], hmed: float) -> List[Tuple[float, float]]:
    """Colonne dei numeri: dalle righe "complete" (il numero di valori più frequente nel blocco) si prende,
    per ogni posizione, la mediana dell'inizio e della fine dei numeri. Le righe lette male (cifre
    spezzate, valori mancanti) non spostano così le colonne."""
    conteggi = [len(_numeri_decimali(r)) for r in righe]
    validi = [c for c in conteggi if c >= 2]
    if not validi:
        return []
    k = max(set(validi), key=lambda c: (validi.count(c), c))
    complete = [_numeri_decimali(r) for r, c in zip(righe, conteggi) if c == k]
    colonne = []
    for i in range(k):
        x0 = sorted(r[i]["x0"] for r in complete)
        x1 = sorted(r[i]["x1"] for r in complete)
        colonne.append((x0[len(x0) // 2], x1[len(x1) // 2]))
    # colonne quasi sovrapposte (numeri di una riga spezzati in due) si uniscono
    unite: List[Tuple[float, float]] = []
    for c in colonne:
        if unite and c[0] < unite[-1][1] - hmed:
            unite[-1] = (unite[-1][0], max(unite[-1][1], c[1]))
        else:
            unite.append(c)
    return unite


def _ripara_numeri(dati: List[List[str]]) -> None:
    """Pulisce le celle dei numeri: toglie i segni sparsi letti dall'OCR ("o 0,88 I") e riunisce le cifre
    spezzate ("0,50836741 35" -> "0,5083674135"); se manca la virgola ("1 2693436658") la rimette dove
    la hanno le altre celle della colonna."""
    n_col = max((len(r) for r in dati), default=0)
    for c in range(1, n_col):
        celle = [r[c] for r in dati if c < len(r)]
        forme = [(len(m.group(1)), len(m.group(2))) for x in celle for m in [re.fullmatch(r"(\d+),(\d+)", x.strip())] if m]
        tipica = max(set(forme), key=forme.count) if forme else None
        for r in dati:
            if c >= len(r) or not r[c]:
                continue
            pezzi = [p for p in r[c].split() if re.fullmatch(r"[\d.,]+", p)]
            if not pezzi:
                r[c] = ""
                continue
            # più numeri interi nella cella: sono due colonne lette insieme, si tiene il primo
            if sum(1 for p in pezzi if re.fullmatch(r"\d+,\d+", p)) >= 2:
                r[c] = next(p for p in pezzi if re.fullmatch(r"\d+,\d+", p))
                continue
            unito = "".join(pezzi)
            if re.fullmatch(r"\d+", unito) and tipica and len(unito) == sum(tipica):
                unito = f"{unito[:tipica[0]]},{unito[tipica[0]:]}"
            r[c] = unito


def _ripara_codici(dati: List[List[str]]) -> None:
    """Numeri di categoria letti male o persi ("?", "ll 12", "87" tra 27 e 29): se le righe vicine formano
    la sequenza 1, 2, 3..., il numero mancante si ricava da quelle."""
    con_etichetta = [r for r in dati if r[0].strip()]
    for r in con_etichetta:
        r[0] = re.sub(r"^\s*(\d{1,2})[°º'’.:]+\s*", r"\1 ", r[0])
    codici: List[Optional[int]] = []
    for r in con_etichetta:
        m = re.match(r"^\s*(\d{1,2})(?![\d,])", r[0])
        codici.append(int(m.group(1)) if m else None)
    if sum(c is not None for c in codici) < max(3, len(codici) // 2):
        return
    for i, c in enumerate(codici):
        prima = codici[i - 1] if i > 0 else None
        dopo = codici[i + 1] if i + 1 < len(codici) else None
        if prima is None or c == prima + 1:
            continue
        if dopo == prima + 2 or (dopo is None and i == len(codici) - 1 and (c is None or c <= prima)):
            nuovo = prima + 1
            r0 = con_etichetta[i][0]
            descr = re.sub(r"^\s*(?:\d{1,3}\S*|[^\w\s]+|\w{1,2}\b)?\s*(?:\d{1,2}\b)?\s*", "", r0)
            con_etichetta[i][0] = f"{nuovo} {descr}".strip()
            codici[i] = nuovo


def _tabelle(righe: List[List[Dict[str, Any]]]) -> List[List[List[str]]]:
    tabelle = []
    tutte = [p["h"] for r in righe for p in r]
    hmed = sorted(tutte)[len(tutte) // 2] if tutte else 10
    for a, b in _blocchi(righe):
        corpo = righe[a:b]
        colonne = _colonne(corpo, hmed)
        if len(colonne) < 2:
            continue
        x_primo = colonne[0][0] - hmed
        centri = [(x0 + x1) / 2 for x0, x1 in colonne]
        # fine delle etichette: le parole non numeriche a sinistra della prima colonna di numeri
        fine_etichette = max((p["x1"] for r in corpo for p in r
                              if p["x1"] <= x_primo + hmed and not _RE_DEC.match(p["t"])), default=x_primo)

        # le intestazioni stanno spesso a sinistra dei numeri ("fissa €/mq" sopra "0,628" allineato a destra)
        inizio_intestazioni = colonne[0][0] - 1.5 * (colonne[0][1] - colonne[0][0] + hmed)

        def cella(p, intestazione: bool = False) -> Optional[int]:
            c = (p["x0"] + p["x1"]) / 2
            if c <= (inizio_intestazioni if intestazione else fine_etichette):
                return None
            # numeri allineati a destra: la colonna i va dalla fine della colonna precedente alla sua fine
            for i, (_, x1) in enumerate(colonne):
                if c <= x1 + hmed:
                    return i
            return len(colonne) - 1

        def riga_tabella(r, intestazione: bool = False) -> List[str]:
            etichetta, celle = [], [[] for _ in colonne]
            for p in r:
                i = cella(p, intestazione)
                if i is None:
                    etichetta.append(p["t"])
                else:
                    celle[i].append(p["t"])
            return [" ".join(etichetta)] + [" ".join(c) for c in celle]

        # intestazione: fino a tre righe sopra il blocco senza numeri decimali
        intest = []
        for r in righe[max(0, a - 4):a]:
            if len(_numeri_decimali(r)) == 0:
                intest.append(riga_tabella(r, True))
        testo_intest = " ".join(" ".join(c) for c in intest)
        etichette = [""] * (len(colonne) + 1)
        for r in intest:
            for i, c in enumerate(r):
                if c:
                    etichette[i] = f"{etichette[i]} {c}".strip()
        dati = [riga_tabella(r) for r in corpo if _numeri_decimali(r)]
        _ripara_numeri(dati)
        # righe spezzate dall'OCR: una riga con solo l'etichetta e la successiva con soli numeri
        unite = []
        for r in dati:
            if unite and not r[0] and unite[-1][0] and not any(unite[-1][1:]):
                unite[-1] = [unite[-1][0]] + r[1:]
            else:
                unite.append(r)
        dati = [r for r in unite if any(r[1:])]
        domestica = bool(re.search(r"domestic|component|occupant|\bka\b|\bkb\b", testo_intest, flags=re.IGNORECASE)) and not re.search(
            r"non\s+domestic|\bkc\b|\bkd\b|categori", testo_intest, flags=re.IGNORECASE)
        if domestica:
            etichette[0] = f"{etichette[0]} componenti".strip()
            # numeri dei componenti persi dall'OCR: in una tabella di 6-7 righe sono 1, 2, 3...
            if len(dati) <= 8:
                for k, r in enumerate(dati, start=1):
                    if not re.match(r"^\s*[1-9]\b", r[0]):
                        r[0] = str(k)
        else:
            if not re.search(r"categori|attivit", etichette[0], flags=re.IGNORECASE):
                etichette[0] = f"{etichette[0]} categoria".strip()
            _ripara_codici(dati)
        tabelle.append([etichette] + dati)
    return tabelle


def leggi_pagina(img, gradi: Optional[int] = None, valuta=None) -> Dict[str, Any]:
    """OCR di una pagina: testo per righe e tabelle ricostruite. gradi: rotazione già nota (None = la cerca).

    valuta(lettura) -> numero di tariffe valide: se la prima lettura ne trova poche si riprova con la
    pulizia per gli sfondi a retino e si tiene la lettura migliore."""
    pagina = raddrizza_inclinazione(_ruota(img, gradi).convert("L"))
    migliore: Optional[Dict[str, Any]] = None
    voto_migliore = -1
    for retinata in (False, True):
        righe = _righe(_parole(_togli_linee(pagina, retinata)))
        lettura = {"testo": _testo_righe(righe), "tabelle": _tabelle(righe)}
        voto = valuta(lettura) if valuta else 0
        if voto > voto_migliore:
            migliore, voto_migliore = lettura, voto
        if valuta is None or voto >= 5:
            break
    return migliore


def punteggio(testo: str) -> int:
    """Quanto una pagina sembra contenere tariffe: parole chiave e numeri con la virgola."""
    parole = len(_RE_PAROLE_TARIFFE.findall(testo))
    numeri = len(re.findall(r"\d,\d{2,}", testo))
    return parole * 2 + min(numeri, 60) if numeri >= 4 else parole
