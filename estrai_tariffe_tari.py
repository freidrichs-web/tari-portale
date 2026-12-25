"""Tariffe TARI per comune e anno, lette dalle delibere TARI (documento e allegati -atN).

Usa i link risolti da scraper_tari.py (manifest_tari/<anno>.json). Elabora solo le delibere TARI non ancora
presenti nel riepilogo; i PDF vengono scaricati in una cartella temporanea ed eliminati subito dopo.
"""

import concurrent.futures
import csv
import json
import os
import re
import shutil
import signal
import tempfile
import time
from typing import Any, Dict, List

import requests

import tariffe_tari as tt

MANIFEST_DIR = "manifest_tari"
EXPORT_DIR = "export_tari"
MAX_PAGINE_TABELLE = 60
# OCR in due passate: una lettura veloce (100 dpi) di tutte le pagine scansionate per trovare quelle con
# le tariffe, poi la lettura completa (300 dpi, pagine raddrizzate, tabelle ricostruite) delle migliori
MAX_PAGINE_LETTURA_RAPIDA = 40
MAX_PAGINE_OCR = 8
OCR_DPI_RAPIDO = 100
OCR_DPI = 300
# tempo massimo della lettura veloce per un file: oltre si leggono bene le pagine migliori trovate fin lì
TEMPO_LETTURA_RAPIDA = 100
# Tempo massimo per una delibera (documento e allegati): una delibera anomala non deve bloccare il blocco
TEMPO_MASSIMO_DELIBERA = 480
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"}

COLONNE_TARIFFE = [
    "codice_catastale", "comune", "provincia", "regione", "anno", "numero_delibera", "data_delibera",
    "url_delibera", "file_fonte", "tipo_utenza", "componenti", "categoria_codice", "descrizione",
    "quota_fissa", "quota_fissa_raw", "unita_quota_fissa", "quota_variabile", "quota_variabile_raw",
    "unita_quota_variabile", "tariffa_totale", "modalita_estrazione", "serie_principale",
]
# Versione del lettore delle tariffe (tariffe_tari.py + questo file). Va aumentata quando la lettura
# migliora: le delibere lette con una versione precedente vengono rielaborate dai run successivi.
VERSIONE_LETTORE = "9"
# Versioni precedenti le cui letture restano valide quando la delibera ha già la serie delle tariffe
# domestiche: la versione 6 aggiunge solo le righe domestiche a più colonne (Ka/Kb, codici del gestore,
# variabile prima della fissa), quindi si rileggono solo le delibere che non le avevano.
VERSIONI_VALIDE_CON_DOMESTICHE = {"5", "6", "7", "8"}

COLONNE_RIEPILOGO = [
    "codice_catastale", "comune", "provincia", "regione", "anno", "numero_delibera", "data_delibera",
    "nome_file_principale", "url_delibera", "url_allegati", "stato_estrazione", "metodo", "tariffe_trovate",
    "anno_tariffe_confermate", "nota_mef", "versione_lettore",
]


def _scarica(sess: requests.Session, url: str, dest: str) -> bool:
    for tentativo in range(2):
        try:
            r = sess.get(url, timeout=90)
            if r.status_code == 200 and r.content[:4] == b"%PDF":
                with open(dest, "wb") as f:
                    f.write(r.content)
                return True
        except Exception:
            time.sleep(2 * (tentativo + 1))
    return False


def _ocr_pagine(path: str, numeri_pagina: List[int]) -> tuple[str, List[List[List[str]]]]:
    """OCR delle pagine scansionate indicate (1-based): testo e tabelle ricostruite.

    Prima una lettura veloce di tutte (fino a MAX_PAGINE_LETTURA_RAPIDA) per dare un punteggio
    "sembra una pagina di tariffe" e trovare le pagine girate; poi lettura completa delle migliori.
    """
    from pdf2image import convert_from_path
    import ocr_tari

    inizio = time.time()
    punteggi: List[tuple[int, int, int]] = []  # (punteggio, pagina, rotazione)
    for n in numeri_pagina[:MAX_PAGINE_LETTURA_RAPIDA]:
        if time.time() - inizio > TEMPO_LETTURA_RAPIDA:
            break
        for img in convert_from_path(path, dpi=OCR_DPI_RAPIDO, first_page=n, last_page=n, thread_count=1):
            p, gradi = ocr_tari.lettura_rapida(img)
            punteggi.append((p, n, gradi))
    scelte = sorted(punteggi, reverse=True)[:MAX_PAGINE_OCR]
    scelte = [s for s in scelte if s[0] >= 6] or scelte[:2]
    def valuta(lettura: Dict[str, Any]) -> int:
        trovate = [r for t in lettura["tabelle"] for r in tt.tariffe_da_tabella(t)]
        trovate += tt.tariffe_da_testo(tt.pulisci_ocr(lettura["testo"]))
        return sum(1 for r in trovate if tt.plausibile(r))

    testi: List[str] = []
    tabelle: List[List[List[str]]] = []
    for _, n, gradi in sorted(scelte, key=lambda s: s[1]):
        for img in convert_from_path(path, dpi=OCR_DPI, first_page=n, last_page=n, thread_count=1):
            letta = ocr_tari.leggi_pagina(img, gradi=gradi, valuta=valuta)
            testi.append(letta["testo"])
            tabelle += letta["tabelle"]
    return tt.pulisci_ocr("\n".join(testi)), tabelle


def _tariffe_pdf(path: str) -> tuple[List[tuple[List[Dict[str, Any]], str]], str]:
    """Letture di un PDF ([(tariffe, metodo)]) e il suo testo.

    Tabelle e righe di testo vengono lette entrambe (una tabella riconosciuta non esclude tariffe
    scritte come testo). Le pagine senza testo (scansioni, anche dentro documenti per il resto
    digitali) passano dall'OCR, pagina per pagina.
    """
    import pdfplumber

    letture: List[tuple[List[Dict[str, Any]], str]] = []
    testo = ""
    pagine_scansionate: List[int] = []
    try:
        with pdfplumber.open(path) as pdf:
            pagine = pdf.pages[:MAX_PAGINE_TABELLE]
            da_tabelle: List[Dict[str, Any]] = []
            testi_pagina = []
            for i, pg in enumerate(pagine, start=1):
                for tabella in pg.extract_tables():
                    da_tabelle += tt.tariffe_da_tabella(tabella)
                t = pg.extract_text() or ""
                testi_pagina.append(t)
                # pagina scansionata: quasi senza testo, o occupata in gran parte da un'immagine
                # (le scansioni hanno spesso un piccolo strato di testo, es. intestazioni o timbri)
                area_pagina = float(pg.width * pg.height) or 1.0
                area_immagini = sum(float(im.get("width", 0)) * float(im.get("height", 0)) for im in pg.images)
                if len(re.sub(r"\s+", "", t)) < 50 or area_immagini / area_pagina > 0.4:
                    pagine_scansionate.append(i)
            letture.append((da_tabelle, "tabella"))
            testo = "\n".join(testi_pagina)
    except Exception:
        pagine_scansionate = list(range(1, MAX_PAGINE_LETTURA_RAPIDA + 1))

    if len(re.sub(r"\s+", "", testo)) >= 200:
        letture.append((tt.tariffe_da_testo(testo), "testo"))

    if pagine_scansionate:
        try:
            testo_ocr, tabelle_ocr = _ocr_pagine(path, pagine_scansionate)
            da_tabelle_ocr: List[Dict[str, Any]] = []
            for tabella in tabelle_ocr:
                da_tabelle_ocr += tt.tariffe_da_tabella(tabella)
            letture.append((da_tabelle_ocr, "ocr_tabella"))
            letture.append((tt.tariffe_da_testo(testo_ocr), "ocr"))
            testo = f"{testo}\n{testo_ocr}"
        except ImportError:
            # librerie dell'OCR mancanti (opencv, pytesseract): meglio fermarsi che segnare la delibera
            # come letta senza aver fatto l'OCR
            raise
        except TempoScaduto:
            raise
        except Exception:
            pass
    if not letture:
        letture.append(([], "nessun_testo"))
    return letture, testo


# La delibera conferma le tariffe stesse ("conferma tariffe TARI per l'anno 2027", "confermare, per l'anno
# 2027, l'articolazione tariffaria dell'anno 2026", "le tariffe ... sono confermate"), non altro vicino
# alla parola tariffe ("determinazione delle tariffe ... confermando la procedura di approvazione").
_RE_CONFERMA = re.compile(
    r"conferm\w*\s*,?\s*(?:per\s+l['’]\s*anno\s+\d{4}\s*,?\s*)?(?:anche\s+)?(?:(?:le|gli|i|l['’])\s*)?"
    r"(?:tariff\w*|articolazione\s+tariffaria)|"
    r"(?:tariff\w*|articolazione\s+tariffaria)(?:\s+[\w'’/.-]+){0,6}?\s+(?:sono|vengono|restano|siano|vengano)\s+confermat",
    flags=re.IGNORECASE,
)


def anno_tariffe_confermate(testo: str, anno: str) -> str:
    """Se la delibera conferma tariffe già approvate, l'anno di quelle tariffe ("" se non è una conferma).

    Es. "confermare, per l'anno 2027, l'articolazione tariffaria dell'anno 2026" -> "2026".
    In mancanza di un anno esplicito si intende l'anno precedente.
    """
    testo = re.sub(r"\s+", " ", testo)
    m = _RE_CONFERMA.search(testo)
    if not m:
        return ""
    finestra = testo[m.start(): m.end() + 200]
    anni = [a for a in re.findall(r"\b(20\d{2})\b", finestra) if a < anno]
    return anni[-1] if anni else str(int(anno) - 1)


class TempoScaduto(Exception):
    pass


def _tempo_scaduto(*_):
    raise TempoScaduto()


def elabora_delibera(atto: Dict[str, Any]) -> Dict[str, Any] | None:
    """Elabora una delibera entro TEMPO_MASSIMO_DELIBERA secondi; oltre, la registra come "tempo_scaduto"."""
    signal.signal(signal.SIGALRM, _tempo_scaduto)
    signal.alarm(TEMPO_MASSIMO_DELIBERA)
    try:
        return _elabora_delibera(atto)
    except TempoScaduto:
        print(f"Tempo scaduto ({TEMPO_MASSIMO_DELIBERA}s): {atto['comune']} {atto['nome_file_principale']}", flush=True)
        return {"atto": atto, "tariffe": [], "metodo": "tempo_scaduto", "anno_confermato": ""}
    finally:
        signal.alarm(0)


def _elabora_delibera(atto: Dict[str, Any]) -> Dict[str, Any] | None:
    scadenza = float(os.environ.get("SCADENZA_ESTRAZIONE_EPOCH") or 0)
    if scadenza and time.time() > scadenza:
        return None
    urls = [atto["url_documento"]] + [atto.get(f"url_allegato_at{i}", "") for i in range(1, 4)]
    urls += [u for u in (atto.get("altri_allegati") or "").split() if u]
    urls = [u for u in urls if u]
    cartella = tempfile.mkdtemp(prefix="tari_")
    sess = requests.Session()
    sess.headers.update(HEADERS)
    try:
        t0 = time.time()
        file_locali = []
        for i, url in enumerate(urls):
            dest = os.path.join(cartella, f"{i}.pdf")
            if not _scarica(sess, url, dest):
                return None  # download non riuscito: la delibera resta da fare al run successivo
            file_locali.append((url, dest))

        t_download = time.time() - t0
        # Allegati prima del documento: di solito le tariffe sono negli allegati
        ordine = file_locali[1:] + file_locali[:1]
        tariffe: List[Dict[str, Any]] = []
        metodi: List[str] = []
        visti: set = set()
        voci_da_tabella: set = set()
        letture = []
        testi = []
        for url, path in ordine:
            letture_file, testo_file = _tariffe_pdf(path)
            letture += [(url, righe, metodo) for righe, metodo in letture_file]
            testi.append(testo_file)
        # prima le letture da tabella, più affidabili: a parità di voce vincono sul testo
        letture.sort(key=lambda x: {"tabella": 0, "testo": 1, "ocr_tabella": 2, "ocr": 3}.get(x[2], 4))
        for url, righe, metodo in letture:
            for r in righe:
                if not r.get("quota_fissa") and not r.get("quota_variabile"):
                    continue  # righe a zero (categorie non presenti nel comune)
                if not tt.plausibile(r):
                    continue
                # la stessa tariffa può comparire nella tabella e nel testo (o in documento e allegato)
                voce = r["componenti"] or r["categoria_codice"] or r["descrizione"]
                chiave = (r["tipo_utenza"], voce, r["quota_fissa_raw"], r["quota_variabile_raw"])
                if chiave in visti:
                    continue
                # una voce già letta da una tabella non riceve altre versioni dal testo o dall'OCR,
                # che in quei documenti prendono spesso colonne sbagliate (importi totali, superfici)
                if metodo != "tabella" and (r["tipo_utenza"], voce) in voci_da_tabella:
                    continue
                visti.add(chiave)
                if metodo in ("tabella", "ocr_tabella"):
                    voci_da_tabella.add((r["tipo_utenza"], voce))
                tariffe.append({**r, "file_fonte": url, "modalita_estrazione": metodo})
                metodi.append(metodo)
        tariffe = tt.coerenti(tariffe)
        metodi = [t["modalita_estrazione"] for t in tariffe]
        metodo = "+".join(sorted(set(metodi))) or "+".join(sorted({m for _, _, m in letture}))
        anno_confermato = "" if tariffe else anno_tariffe_confermate("\n".join(testi), atto["anno"])
        if time.time() - t0 > 60:
            print(f"  lenta: {atto['comune']} {len(urls)} file, download {t_download:.0f}s, "
                  f"lettura {time.time() - t0 - t_download:.0f}s", flush=True)
        return {"atto": atto, "tariffe": tariffe, "metodo": metodo, "anno_confermato": anno_confermato}
    finally:
        shutil.rmtree(cartella, ignore_errors=True)


def stato_delibera(atto: Dict[str, Any], esito: Dict[str, Any]) -> tuple[str, str]:
    """Stato della delibera e anno delle tariffe valide, tenendo conto della nota del MEF.

    - tariffa_corrispettiva: TARI puntuale fissata e riscossa dal gestore, le tariffe non sono nella delibera
    - tariffe_inapplicabili: delibera approvata oltre il termine di legge, valgono le tariffe dell'anno prima
      (se le tariffe sono state lette restano nel file, ma lo stato dice che non valgono per l'anno)
    - conferma_anno_precedente: la delibera conferma tariffe già approvate (anno in anno_tariffe_confermate)
    """
    nota = (atto.get("note") or "").upper()
    anno_prec = str(int(atto["anno"]) - 1)
    if esito["metodo"] == "tempo_scaduto":
        return "tempo_scaduto", ""
    if "INAPPLICABIL" in nota:
        return "tariffe_inapplicabili", anno_prec
    if esito["tariffe"]:
        return "ok", ""
    if "CORRISPETTIVA" in nota:
        return "tariffa_corrispettiva", ""
    if esito["anno_confermato"]:
        return "conferma_anno_precedente", esito["anno_confermato"]
    if nota.startswith("CONFERMA"):
        return "conferma_anno_precedente", anno_prec
    return "nessuna_tariffa_riconosciuta", ""


def _leggi_csv(path: str) -> List[Dict[str, str]]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter=";"))


def _scrivi_csv(path: str, colonne: List[str], righe: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=colonne, delimiter=";", extrasaction="ignore")
        w.writeheader()
        w.writerows(righe)
    os.replace(tmp, path)


def _numero_csv(v: Any) -> Any:
    return "" if v in ("", None) else round(float(v), 6)


def main() -> None:
    anni = [a for a in re.split(r"[\s,;]+", os.environ.get("ANNI_TARI", "")) if a]
    max_atti = int(os.environ.get("MAX_ATTI_PER_RUN") or 0)
    workers = int(os.environ.get("EXTRACT_WORKERS") or min(4, os.cpu_count() or 2))
    for anno in anni:
        path_man = os.path.join(MANIFEST_DIR, f"{anno}.json")
        if not os.path.exists(path_man):
            continue
        with open(path_man, "r", encoding="utf-8") as f:
            atti = json.load(f).get("atti", {})
        path_tar = os.path.join(EXPORT_DIR, anno, f"tariffe_tari_{anno}.csv")
        path_riep = os.path.join(EXPORT_DIR, anno, f"riepilogo_tariffe_tari_{anno}.csv")
        riepilogo = {r["nome_file_principale"]: r for r in _leggi_csv(path_riep)}
        tariffe = _leggi_csv(path_tar)

        con_domestiche = {r.get("url_delibera") for r in tariffe
                          if r.get("tipo_utenza") == "domestica" and r.get("serie_principale") == "si"}

        def da_rileggere(a: Dict[str, Any]) -> bool:
            versione = riepilogo.get(a["nome_file_principale"], {}).get("versione_lettore")
            if versione == VERSIONE_LETTORE:
                return False
            return not (versione in VERSIONI_VALIDE_CON_DOMESTICHE and a["url_documento"] in con_domestiche)

        da_fare = [
            a for k, a in atti.items()
            if k.startswith(f"D|{anno}|") and a.get("tributo", "").strip().upper() == "TARI"
            and a.get("link_completi") and da_rileggere(a)
        ]
        # prima le delibere mai lette, poi quelle da rileggere con il lettore aggiornato
        da_fare.sort(key=lambda a: a["nome_file_principale"] in riepilogo)
        if max_atti:
            da_fare = da_fare[:max_atti]
        print(f"[{anno}] delibere TARI da elaborare: {len(da_fare)} (già nel riepilogo: {len(riepilogo)})", flush=True)
        if not da_fare:
            continue

        fatti = 0
        with concurrent.futures.ProcessPoolExecutor(max_workers=workers) as ex:
            for esito in ex.map(elabora_delibera, da_fare, chunksize=1):
                if esito is None:
                    continue
                a = esito["atto"]
                if a["nome_file_principale"] in riepilogo:
                    # rielaborazione: le righe della lettura precedente vengono sostituite
                    tariffe = [r for r in tariffe if r.get("url_delibera") != a["url_documento"]]
                base = {
                    "codice_catastale": a["codice_catastale"], "comune": a["comune"], "provincia": a["provincia"],
                    "regione": a["regione"], "anno": a["anno"], "numero_delibera": a["numero_atto"],
                    "data_delibera": a["data_atto"],
                }
                for r in esito["tariffe"]:
                    domestica = r["tipo_utenza"].startswith("domestica")
                    tariffe.append({
                        **base, "url_delibera": a["url_documento"], "file_fonte": r["file_fonte"],
                        "tipo_utenza": r["tipo_utenza"], "componenti": r["componenti"],
                        "categoria_codice": r["categoria_codice"], "descrizione": r["descrizione"],
                        "quota_fissa": _numero_csv(r["quota_fissa"]), "quota_fissa_raw": r["quota_fissa_raw"],
                        "unita_quota_fissa": "euro_mq",
                        "quota_variabile": _numero_csv(r["quota_variabile"]), "quota_variabile_raw": r["quota_variabile_raw"],
                        "unita_quota_variabile": "euro_anno" if domestica else "euro_mq",
                        "tariffa_totale": _numero_csv(r["tariffa_totale"]),
                        "modalita_estrazione": r["modalita_estrazione"],
                        "serie_principale": r.get("serie_principale", ""),
                    })
                allegati = [a.get(f"url_allegato_at{i}", "") for i in range(1, 4)] + (a.get("altri_allegati") or "").split()
                stato, anno_conf = stato_delibera(a, esito)
                riepilogo[a["nome_file_principale"]] = {
                    **base, "nome_file_principale": a["nome_file_principale"], "url_delibera": a["url_documento"],
                    "url_allegati": " ".join(u for u in allegati if u),
                    "stato_estrazione": stato,
                    "metodo": esito["metodo"], "tariffe_trovate": len(esito["tariffe"]),
                    "anno_tariffe_confermate": anno_conf,
                    "nota_mef": (a.get("note") or "").strip(),
                    # una delibera andata oltre il tempo massimo viene ripresa dopo quelle mai lette
                    "versione_lettore": "" if esito["metodo"] == "tempo_scaduto" else VERSIONE_LETTORE,
                }
                fatti += 1
                if fatti % 50 == 0:
                    print(f"  [{anno}] elaborate {fatti}/{len(da_fare)}", flush=True)

        chiave_ord = lambda r: (r["codice_catastale"], r.get("nome_file_principale") or r.get("url_delibera", ""))
        _scrivi_csv(path_riep, COLONNE_RIEPILOGO, sorted(riepilogo.values(), key=chiave_ord))
        _scrivi_csv(path_tar, COLONNE_TARIFFE, sorted(tariffe, key=lambda r: (r["codice_catastale"], r["url_delibera"], r["tipo_utenza"], str(r["componenti"]), str(r["categoria_codice"]))))
        ok = sum(1 for r in riepilogo.values() if r["stato_estrazione"] == "ok")
        print(f"  [{anno}] elaborate ora: {fatti} | delibere con tariffe: {ok}/{len(riepilogo)} | righe tariffe: {len(tariffe)}", flush=True)


if __name__ == "__main__":
    main()
