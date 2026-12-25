"""Lettura delle tariffe TARI dalle tabelle delle delibere (e dei loro allegati).

Ogni comune usa un formato diverso; le tabelle utili hanno però sempre una colonna per la quota
fissa e una per la quota variabile, con righe per le utenze domestiche (per numero di componenti)
e per le categorie di utenze non domestiche. I coefficienti (Ka, Kb, Kc, Kd) e le grandezze di
calcolo (Quf, Quv, Cu, superfici, numero di utenze) vengono scartati.
"""

import re
from typing import Any, Dict, List, Optional

_RE_NUMERO = re.compile(r"^-?\d{1,3}(?:[.\s]\d{3})*(?:,\d+)?$|^-?\d+(?:[.,]\d+)?$")

# Colonne da non confondere con le tariffe
_ESCLUSI_COLONNA = re.compile(
    r"coeff|\bqu[fv]\b|\bqapf\b|\bcu\b|media|persona|superf|(?<!/)(?<!/\s)\bmq\b(?!\.)|numero|n\.\s*ut|"
    r"famiglie\b(?!.*tariff)|%|kg|costi|ctu|ctn|lord",
    flags=re.IGNORECASE,
)
# Ka/Kb/Kc/Kd: colonna dei coefficienti, salvo intestazioni come "QUOTA FISSA Ka Euro/m2" (quota calcolata con Ka)
_COEFFICIENTE = re.compile(r"\bk[abcd]\b", flags=re.IGNORECASE)
_QUOTA_O_TARIFFA = re.compile(r"quota|tariff|euro|€", flags=re.IGNORECASE)
# colonna del numero di componenti ("N. Componenti", "numero componenti nucleo familiare", "Nucleo familiare")
_COLONNA_COMPONENTI = re.compile(r"component|occupant|nucleo", flags=re.IGNORECASE)
_CELLA_COMPONENTI = re.compile(r"^(>\s*=?\s*)?([1-9])\s*(?:$|o\s+pi|ed?\s+oltre|\+|o\s+superior|e\s+pi|component|occupant|person|resident)",
                               flags=re.IGNORECASE)
_FISSA = re.compile(r"fiss|\bfis\.|\btf\b|\bqf\b|p\.\s*f", flags=re.IGNORECASE)
_VARIABILE = re.compile(r"variab|\bvar\.|\btv\b|\bqv\b|p\.\s*v", flags=re.IGNORECASE)
_TOTALE = re.compile(r"totale|complessiv", flags=re.IGNORECASE)
_TARIFFA_GENERICA = re.compile(r"tariff|€|euro", flags=re.IGNORECASE)

_NUMERI_IN_LETTERE = {"un": "1", "uno": "1", "una": "1", "due": "2", "tre": "3", "quattro": "4", "cinque": "5", "sei": "6", "sette": "7"}
_RE_COMPONENTI = re.compile(
    r"(\d|un|uno|una|due|tre|quattro|cinque|sei|sette)\s*(?:o\s+pi[uù]'?\s*|e\s+oltre\s+|o\s*\+\s*|\+\s*|o\s+superiore\s+)?(?:componenti|componente|occupanti|occupante|persone|persona|residenti|residente)\b"
    r"|famiglie\s+di\s+(\d)|nucle[oi]\s+(?:familiar[ei]\s+)?(?:di\s+|con\s+)?(\d)|abitazione\s+(\d)\s*$",
    flags=re.IGNORECASE,
)
_RE_DOMESTICA = re.compile(r"domestic|component|occupant|famigli|nucle|abitazion", flags=re.IGNORECASE)
_RE_NON_DOMESTICA = re.compile(r"non\s+domestic|attivit|categori|produttiv", flags=re.IGNORECASE)
_RE_TOTALI = re.compile(r"^\s*(totale|totali|tot\.)\b", flags=re.IGNORECASE)


def numero(cella: str) -> Optional[float]:
    s = (cella or "").strip().replace("€", "").replace("€", "").strip()
    if not s or s in ("-", "--"):
        return None
    # "7 2,93" (cifre separate dall'estrazione) -> "72,93"
    if re.fullmatch(r"\d[\d ]*,\d+", s):
        s = s.replace(" ", "")
    if not _RE_NUMERO.match(s):
        return None
    if "," in s:
        s = s.replace(".", "").replace(" ", "").replace(",", ".")
    else:
        s = s.replace(" ", "")
    try:
        return float(s)
    except ValueError:
        return None


def _raw(cella: str) -> str:
    """Valore come scritto nella delibera, senza gli spazi spuri dell'estrazione ("7 2,93" -> "72,93")."""
    s = (cella or "").replace("€", "").strip()
    return s.replace(" ", "") if re.fullmatch(r"[\d ]+,\d+", s) else s


def _pulisci(c: Any) -> str:
    return re.sub(r"\s+", " ", str(c or "")).strip()


def _intestazioni(righe: List[List[str]]) -> tuple[List[str], int]:
    """Etichette di colonna (righe di intestazione unite) e indice della prima riga di dati."""
    n_col = max(len(r) for r in righe)
    etichette = [""] * n_col
    inizio = 0
    for idx, riga in enumerate(righe[:4]):
        valori = [numero(c) for c in riga]
        if sum(v is not None for v in valori) >= 2 and idx > 0:
            break
        # propaga le intestazioni di gruppo (es. "TARIFFE NETTE") sulle colonne vuote a destra
        ultimo = ""
        for i in range(n_col):
            c = riga[i] if i < len(riga) else ""
            if c:
                ultimo = c
                etichette[i] = f"{etichette[i]} {c}".strip()
            elif ultimo and idx == 0 and re.search(r"tariff|nett|lord", ultimo, flags=re.IGNORECASE):
                etichette[i] = f"{etichette[i]} {ultimo}".strip()
        inizio = idx + 1
    return etichette, inizio


def _colonna(etichette: List[str], pattern: re.Pattern) -> Optional[int]:
    """Prima colonna che corrisponde; se le colonne riportano anni diversi (es. "QUOTA FISSA 2025" e
    "QUOTA FISSA 2026"), quella dell'anno più recente."""
    trovate = [
        i for i, e in enumerate(etichette)
        if pattern.search(e) and not _ESCLUSI_COLONNA.search(e)
        and not (_COEFFICIENTE.search(e) and not _QUOTA_O_TARIFFA.search(e))
    ]
    if not trovate:
        return None
    anni = {i: max(map(int, re.findall(r"\b(20\d\d)\b", etichette[i])), default=0) for i in trovate}
    return max(trovate, key=lambda i: (anni[i], -i)) if any(anni.values()) else trovate[0]


def _esplodi_celle(righe: List[List[Any]]) -> List[List[Any]]:
    """Celle con più valori uno sotto l'altro (tutta la colonna in una cella, separata da a capo):
    se la riga ha almeno due celle con lo stesso numero (>1) di valori, diventa una riga per valore."""
    risultato = []
    for riga in righe:
        parti = []
        for c in riga:
            linee = [l.strip() for l in str(c or "").split("\n") if l.strip()]
            # "€" su una riga e l'importo sulla successiva
            unite: List[str] = []
            for l in linee:
                if unite and unite[-1] in ("€", "-€", "€ -"):
                    unite[-1] = f"{unite[-1]} {l}"
                else:
                    unite.append(l)
            parti.append(unite)
        lunghezze = [len(p) for p in parti if len(p) > 1]
        if len(lunghezze) >= 2 and len(set(lunghezze)) == 1:
            n = lunghezze[0]
            for k in range(n):
                risultato.append([p[k] if len(p) == n else (p[0] if k == 0 and p else "") for p in parti])
        else:
            risultato.append(riga)
    return risultato


def _classifica_riga(etichetta: str, contesto: str) -> Dict[str, Any]:
    testo = f"{etichetta}"
    info: Dict[str, Any] = {"tipo_utenza": "", "componenti": "", "categoria_codice": ""}
    m = _RE_COMPONENTI.search(testo)
    if m:
        n = next(g for g in m.groups() if g).lower()
        info["componenti"] = _NUMERI_IN_LETTERE.get(n, n)
    elif contesto == "domestica" and re.fullmatch(r"\d(\s*(o\s+pi[uù]|\+|e\s+oltre).*)?", etichetta.strip(), flags=re.IGNORECASE):
        # tabelle con intestazione "numero componenti" e righe "1", "2", ..., "6 o più"
        info["componenti"] = etichetta.strip()[0]
        info["tipo_utenza"] = "domestica"
        return info
    if m or (_RE_DOMESTICA.search(testo) and not _RE_NON_DOMESTICA.search(testo)):
        if re.search(r"accessori|pertinenz|\bpert\.|box|cantin", testo, flags=re.IGNORECASE):
            info["tipo_utenza"] = "domestica_pertinenza"
        elif m and re.search(r"compostagg|\baire\b|riduz|agevol|esenz|ridott", testo, flags=re.IGNORECASE):
            info["tipo_utenza"] = "domestica_agevolata"
        elif re.search(r"non\s+resident", testo, flags=re.IGNORECASE) or (
            not m and re.search(r"a\s+disposizione", testo, flags=re.IGNORECASE)
        ):
            # "1 componente compresi gli immobili a disposizione" resta la tariffa domestica di 1 componente
            info["tipo_utenza"] = "domestica_non_residenti"
        elif m:
            info["tipo_utenza"] = "domestica"
        # una riga "domestica" senza numero di componenti (es. "compostaggio domestico") non è una tariffa
        return info
    # codici a due livelli "2 .1 Musei" / "2.10 Negozi": classe 2 (non domestiche), categoria 1 / 10
    m_cat = re.match(r"^\s*\d\s*\.\s*(\d{1,2}[a-z]?)\b", etichetta) or re.match(
        r"^\s*(?:T0?)?(\d{1,3}(?:[a-z](?![a-zà-ÿ]))?)(?=[\s.\-)]|[A-ZÀ-Ý]|$)", etichetta
    )
    if m_cat or contesto == "non_domestica":
        info["tipo_utenza"] = "non_domestica"
        if m_cat:
            codice = m_cat.group(1)
            # "101-Musei" / "T0101": le prime cifre indicano la classe del comune, conta la categoria
            if len(codice) == 3 and codice.isdigit() and codice[0] in "123":
                codice = str(int(codice[1:]))
            info["categoria_codice"] = codice
    return info


def plausibile(r: Dict[str, Any]) -> bool:
    """Scarta valori fuori scala, segno che la tabella non era di tariffe (es. percentuali, totali, coefficienti).

    Utenze domestiche: quota fissa tra 0,03 e 3,5 euro/m², quota variabile tra 5 e 1.500 euro l'anno.
    Una quota fissa uguale al numero di componenti (1, 2, 3...) è la colonna dei componenti letta per errore.
    """
    fissa, variabile = r.get("quota_fissa"), r.get("quota_variabile")
    fissa = fissa if isinstance(fissa, (int, float)) else None
    variabile = variabile if isinstance(variabile, (int, float)) else None
    if fissa is None and variabile is None:
        return False
    if r["tipo_utenza"].startswith("domestica"):
        comp = str(r.get("componenti") or "")
        if fissa is not None and comp.isdigit() and abs(fissa - int(comp)) < 1e-9:
            return False
        return (fissa is None or 0.03 <= fissa <= 3.5) and (variabile is None or 5 <= variabile <= 1500)
    return (fissa is None or 0 < fissa <= 50) and (variabile is None or 0 <= variabile <= 50)


def coerenti(righe: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Controllo sull'insieme delle tariffe domestiche lette da uno stesso file.

    Per ogni numero di componenti sceglie la lettura che continua la serie crescente (le quote non
    scendono con più componenti), preferendo le righe senza qualifiche ("Due componenti", non "Due
    componenti-Aree non servite") e, a parità, la prima nel documento; la marca con serie_principale = "si": è quella da usare per grafici e
    confronti. Le altre letture restano con serie_principale = "no" (tariffe ridotte, non residenti, zone).
    Le righe domestiche di un file vengono scartate solo se non possono essere tariffe: quota fissa fatta
    di interi in sequenza (1, 2, 3...) oppure quota fissa e variabile che calano entrambe al crescere
    dei componenti.
    """
    per_file: Dict[Any, List[Dict[str, Any]]] = {}
    for r in righe:
        r.setdefault("serie_principale", "")
        if r.get("tipo_utenza") == "domestica" and str(r.get("componenti") or "").isdigit():
            r["serie_principale"] = "no"
            per_file.setdefault((r.get("file_fonte"), r.get("modalita_estrazione")), []).append(r)
    scartate = set()

    def val(r, campo):
        v = r.get(campo)
        return v if isinstance(v, (int, float)) else None

    def con_qualifica(r):
        """Riga di un caso particolare ("Due componenti-Aree non servite", "... uso stagionale"): oltre al
        numero di componenti la descrizione ha altre parole."""
        resto = _RE_COMPONENTI.sub("", str(r.get("descrizione") or ""))
        resto = re.sub(r"\b(utenz\w*|domestic\w*|n\.|nucle\w*|familiar\w*|famigli\w*|di|con|da|o|e|pi[uù]|oltre|cat\.?)\b", "", resto,
                       flags=re.IGNORECASE)
        return 1 if re.search(r"[A-Za-zÀ-ÿ]{3,}", resto) else 0

    for gruppo in per_file.values():
        per_comp: Dict[int, List[Dict[str, Any]]] = {}
        posizione = {id(r): i for i, r in enumerate(gruppo)}
        for r in gruppo:
            per_comp.setdefault(int(r["componenti"]), []).append(r)
        scelte: List[Dict[str, Any]] = []
        prec_v, prec_f = None, None
        for comp in sorted(per_comp):
            def costo(r):
                v, f = val(r, "quota_variabile"), val(r, "quota_fissa")
                pen = 0
                if v is None:
                    pen += 1
                if prec_v is not None and v is not None and v < prec_v * 0.97:
                    pen += 2
                if prec_f is not None and f is not None and f < prec_f * 0.97:
                    pen += 1
                # a parità: la riga senza qualifiche, poi la prima nel documento (la tabella principale
                # viene prima delle varianti per zona o per uso)
                return (pen, con_qualifica(r), posizione[id(r)])
            scelta = sorted(per_comp[comp], key=costo)[0]
            scelta["serie_principale"] = "si"
            scelte.append(scelta)
            if val(scelta, "quota_variabile") is not None:
                prec_v = val(scelta, "quota_variabile")
            if val(scelta, "quota_fissa") is not None:
                prec_f = val(scelta, "quota_fissa")
        cali = {}
        for campo in ("quota_fissa", "quota_variabile"):
            valori = [val(r, campo) for r in scelte if val(r, campo) is not None]
            cali[campo] = sum(1 for v1, v2 in zip(valori, valori[1:]) if v2 < v1 * 0.97) if len(valori) >= 3 else 0
            if len(valori) >= 3 and all(float(v).is_integer() for v in valori) and (
                    campo == "quota_fissa" or max(valori) < 20):
                cali[campo] = 99
        if 99 in cali.values() or (cali["quota_fissa"] >= 2 and cali["quota_variabile"] >= 2):
            scartate.update(id(r) for r in gruppo)
    return [r for r in righe if id(r) not in scartate]


def tariffe_da_tabella(righe_grezze: List[List[Any]]) -> List[Dict[str, Any]]:
    righe_grezze = _esplodi_celle([r for r in righe_grezze if r])
    righe = [[_pulisci(c) for c in r] for r in righe_grezze if r and any(_pulisci(c) for c in r)]
    if len(righe) < 2:
        return []
    etichette, inizio = _intestazioni(righe)
    testo_intestazioni = " ".join(etichette)
    c_fissa = _colonna(etichette, _FISSA)
    c_var = _colonna(etichette, _VARIABILE)
    c_tot = _colonna(etichette, _TOTALE)

    risultati: List[Dict[str, Any]] = []
    contesto = "non_domestica" if _RE_NON_DOMESTICA.search(testo_intestazioni) else (
        "domestica" if _RE_DOMESTICA.search(testo_intestazioni) else ""
    )

    # Formato con quota fissa e variabile in colonne distinte
    if c_fissa is not None and c_var is not None and c_fissa != c_var:
        candidati_comp = [i for i, e in enumerate(etichette)
                          if _COLONNA_COMPONENTI.search(e) and i not in (c_fissa, c_var, c_tot)]
        c_comp = max(
            candidati_comp,
            key=lambda i: sum(1 for r in righe[inizio:] if i < len(r) and _CELLA_COMPONENTI.match(r[i])),
            default=None,
        )
        c_cod = next((i for i, e in enumerate(etichette)
                      if re.search(r"(?:^|\s)(?:cat\.?|cod\.?|categoria|n\.?)$", e, flags=re.IGNORECASE)
                      and i not in (c_fissa, c_var, c_tot)
                      and sum(1 for r in righe[inizio:] if i < len(r) and re.fullmatch(r"\d{1,3}[a-z]?", r[i]))
                      >= max(2, (len(righe) - inizio) // 2)), None)
        for riga in righe[inizio:]:
            m_comp = _CELLA_COMPONENTI.match(riga[c_comp]) if c_comp is not None and c_comp < len(riga) else None
            if m_comp:
                # "> 5" = 6 o più, ">= 6" = 6 o più
                n_comp = int(m_comp.group(2)) + (1 if m_comp.group(1) and "=" not in m_comp.group(1) else 0)
                # "Tipo 1 | Cat. 1 | Componenti 1": il numero di componenti è nella sua colonna
                fissa = numero(riga[c_fissa]) if c_fissa < len(riga) else None
                variabile = numero(riga[c_var]) if c_var < len(riga) else None
                if fissa is None and variabile is None:
                    continue
                altri = " ".join(c for i, c in enumerate(riga) if c and i != c_comp and numero(c) is None)
                info = _classifica_riga(f"{n_comp} componenti {altri}".strip(), "domestica")
                if not info["tipo_utenza"]:
                    continue
                risultati.append({
                    **info,
                    "descrizione": f"{n_comp} componenti {altri}".strip(),
                    "quota_fissa": fissa if fissa is not None else "",
                    "quota_fissa_raw": _raw(riga[c_fissa]) if c_fissa < len(riga) else "",
                    "quota_variabile": variabile if variabile is not None else "",
                    "quota_variabile_raw": _raw(riga[c_var]) if c_var < len(riga) else "",
                    "tariffa_totale": (numero(riga[c_tot]) or "") if c_tot is not None and c_tot < len(riga) else "",
                })
                continue
            col_codice = c_cod if c_cod is not None and c_cod < len(riga) else 0
            codice = riga[col_codice] if riga and re.fullmatch(r"(?:T0?)?\d{1,3}[a-z]?(?:\s*o\s+pi[uù].*)?", riga[col_codice], flags=re.IGNORECASE) else ""
            testi = [
                c for i, c in enumerate(riga)
                if c and numero(c) is None and i not in (c_fissa, c_var, c_tot) and not (codice and i == col_codice)
            ]
            # nelle descrizioni restano a volte importi di altre colonne ("€ 4 .580,59", "3,94 6,72 3%"): si tolgono
            testi = [t for t in (re.sub(r"€\s*[\d .,]+", "", c).strip(" -") for c in testi) if len(re.findall(r"[A-Za-zÀ-ÿ]", t)) >= 3]
            etichetta = " ".join(([codice] if codice else []) + testi).strip()
            if not etichetta or _RE_TOTALI.match(etichetta):
                if etichetta and re.search(r"non\s+domestic", etichetta, flags=re.IGNORECASE):
                    contesto = "non_domestica"
                continue
            if re.fullmatch(r"(utenze\s+)?(non\s+)?domestiche", etichetta, flags=re.IGNORECASE):
                contesto = "non_domestica" if "non" in etichetta.lower() else "domestica"
                continue
            fissa = numero(riga[c_fissa]) if c_fissa < len(riga) else None
            variabile = numero(riga[c_var]) if c_var < len(riga) else None
            if fissa is None and variabile is None:
                continue
            info = _classifica_riga(etichetta, contesto)
            if not info["tipo_utenza"]:
                continue
            risultati.append({
                **info,
                "descrizione": etichetta,
                "quota_fissa": fissa if fissa is not None else "",
                "quota_fissa_raw": _raw(riga[c_fissa]) if c_fissa < len(riga) else "",
                "quota_variabile": variabile if variabile is not None else "",
                "quota_variabile_raw": _raw(riga[c_var]) if c_var < len(riga) else "",
                "tariffa_totale": (numero(riga[c_tot]) or "") if c_tot is not None and c_tot < len(riga) else "",
            })
        return risultati

    # Formato con una sola colonna "tariffa" e righe TF-/TV- (o F-/V-) separate
    c_tar = _colonna(etichette, _TARIFFA_GENERICA)
    if c_tar is None:
        return []
    candidati_comp = [i for i, e in enumerate(etichette) if re.search(r"component|occupant", e, flags=re.IGNORECASE)]
    c_comp = max(
        candidati_comp,
        key=lambda i: sum(1 for r in righe[inizio:] if i < len(r) and re.fullmatch(r"\d", r[i])),
        default=None,
    )
    per_chiave: Dict[tuple, Dict[str, Any]] = {}
    in_attesa: Optional[List[str]] = None
    for riga in righe[inizio:]:
        valore = numero(riga[c_tar]) if c_tar < len(riga) else None
        testi = [c for i, c in enumerate(riga) if c and numero(c) is None and i != c_tar]
        if valore is None:
            in_attesa = riga if testi else in_attesa
            continue
        if not testi and in_attesa:
            riga, testi = in_attesa, [c for c in in_attesa if c and numero(c) is None]
        in_attesa = None
        descr = " ".join(testi)
        m_q = re.search(r"\b(TF|TV|F|V)\s*-", descr) or re.search(r"\b(fiss|variab)", descr, flags=re.IGNORECASE)
        if not m_q:
            continue
        quota = "fissa" if m_q.group(1).upper().startswith("F") or m_q.group(1).upper() == "TF" else "variabile"
        descr_pulita = re.sub(r"\b(TF|TV|F|V)\s*-\s*", "", descr).strip()
        codice = riga[0] if re.fullmatch(r"\d{1,3}[a-z]?", riga[0] or "") else ""
        componenti = riga[c_comp] if c_comp is not None and c_comp < len(riga) and re.fullmatch(r"\d", riga[c_comp]) else ""
        if componenti:
            info = {"tipo_utenza": "domestica", "componenti": componenti, "categoria_codice": ""}
            descr_pulita = f"{componenti} componenti"
        else:
            info = _classifica_riga(f"{codice} {descr_pulita}".strip(), "non_domestica" if codice else contesto)
            if not info["tipo_utenza"]:
                continue
        chiave = (info["tipo_utenza"], info["componenti"], info["categoria_codice"] or descr_pulita)
        rec = per_chiave.setdefault(chiave, {
            **info, "descrizione": descr_pulita, "quota_fissa": "", "quota_fissa_raw": "",
            "quota_variabile": "", "quota_variabile_raw": "", "tariffa_totale": "",
        })
        rec[f"quota_{quota}"] = valore
        rec[f"quota_{quota}_raw"] = _raw(riga[c_tar])
    return list(per_chiave.values())


# Righe di testo (OCR delle scansioni o PDF senza tabelle riconoscibili). Una riga vale solo se
# contiene l'etichetta dell'utenza seguita da esattamente due importi (quota fissa e quota variabile):
#   "1 COMPONENTE 0,2726 81,5594", "a) una persona € 0,5006 a) una persona € 71,6287",
#   "3 Stabilimenti balneari € 1,26 3 Stabilimenti balneari € 3,36"
# importo con la virgola, non seguito da "%" (le percentuali delle tabelle di esempio non sono tariffe)
_RE_IMPORTO = re.compile(r"(?<![\d,.])(\d{1,4},\d{2,6})(?![\d,]|\s*%)")
_RE_IMPORTO_EURO = re.compile(r"€\s*(\d{1,4},\d{2,6})")
# codice di categoria seguito dalla descrizione, anche attaccato ("101MUSEI, BIBLIOTECHE")
_RE_CATEGORIA_TESTO = re.compile(r"^(?:T0?)?\d{1,3}(?:[a-z](?![a-zà-ÿ]))?(?:[\s.\-)]+\s*[A-Za-zÀ-ÿ]|[A-ZÀ-Ý])")


def pulisci_ocr(testo: str) -> str:
    """Toglie dal testo OCR i segni dei bordi di tabella e unisce le cifre spezzate ("0, 72" -> "0,72")."""
    testo = re.sub(r"[|\[\]{}_—–]+", " ", testo)
    testo = re.sub(r"(\d),\s+(\d)", r"\1,\2", testo)
    return re.sub(r"[ \t]+", " ", testo)


def _importi_riga(riga: str) -> tuple[List[str], Any]:
    """(fissa e variabile come scritti, totale o "") se la riga ha due importi, o tre con il totale."""
    for testo in (riga, re.sub(r"(?<=\s)(\d) (\d{1,3},\d)", r"\1\2", riga)):
        # la seconda prova unisce cifre spezzate dall'estrazione ("1 0,2092" -> "10,2092"),
        # accettata solo se poi il totale torna
        importi = _RE_IMPORTO_EURO.findall(testo) or _RE_IMPORTO.findall(testo)
        if len(importi) == 3:
            a, b, c = (numero(x) for x in importi)
            if None not in (a, b, c) and abs(a + b - c) <= 0.0002 * max(1.0, c) + 0.0002:
                return importi[:2], c
        elif len(importi) == 2 and testo is riga:
            return importi, ""
    return [], ""


# Righe domestiche con più di due numeri (coefficienti Ka/Kb, superfici, numero di utenze, due anni
# affiancati) o con la quota variabile prima della fissa:
#   "Famiglie di 1 componente 0,80 0,60 0,584240 25,59364"        (Ka, Kb, quota fissa, quota variabile)
#   "101 Utenza domestica Residenziale 1 0.7575 92.2005"         (codice del gestore, decimali col punto)
#   "1 200,5274 € 0,6525 €"                                      (variabile, poi fissa)
# Le colonne si scelgono sull'intera serie 1..n componenti, non riga per riga.
_RE_NUM_VIRGOLA = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+,\d+|\d+,\d+)(?![\d,]|\s*%)")
_RE_NUM_PUNTO = re.compile(r"(?<![\d.,])(\d+\.\d+)(?![\d.]|\s*%)")
_RE_INTERO = re.compile(r"(?<![\d.,])\d+(?:\.\d{3})*(?![\d.,])")
_RE_COMP_IN_FONDO = re.compile(r"(?:^|\s)([1-9])\s*(?:component[ei]|occupant[ei]|persone?)?\s*$", flags=re.IGNORECASE)
_RE_INTESTAZIONE_DOM = re.compile(r"component|occupant|nucle|famigli|domestic", flags=re.IGNORECASE)
_MIN_RIGHE_SERIE = 3


def _decimali(raw: str) -> int:
    return len(re.split(r"[.,]", raw)[-1])


def _righe_domestiche(righe: List[str]) -> List[tuple]:
    """(indice, etichetta, componenti, numeri_raw, senza_etichetta) per le righe con numero di componenti e importi."""
    trovate = []
    for i, riga in enumerate(righe):
        usa_punto = "," not in riga
        regex = _RE_NUM_PUNTO if usa_punto else _RE_NUM_VIRGOLA
        numeri = list(regex.finditer(riga))
        if len(numeri) < 2:
            continue
        testa = riga[:numeri[0].start()].replace("€", " ").strip(" :-|")
        nudo = False
        m = _RE_COMPONENTI.search(testa)
        if m:
            n = next(g for g in m.groups() if g).lower()
            n = _NUMERI_IN_LETTERE.get(n, n)
            etichetta = (testa[:m.start()] + " " + testa[m.end():]).strip()
        else:
            m2 = _RE_COMP_IN_FONDO.search(testa)
            if not m2:
                continue
            n = m2.group(1)
            etichetta = testa[:m2.start()].strip()
            # "1 0,81 1,12 ..." (solo il numero) o "101 Utenza domestica Residenziale 1 ...": l'etichetta deve
            # mancare o parlare di utenze domestiche, altrimenti è il codice di una categoria non domestica
            if etichetta and not _RE_DOMESTICA.search(etichetta):
                continue
            nudo = not etichetta
        if not n.isdigit() or not 1 <= int(n) <= 6:
            continue
        # gli interi tra gli importi (numero di utenze, litri, "480 6") rompono l'allineamento delle colonne
        # solo se stanno in mezzo; si tengono solo i decimali
        trovate.append((i, re.sub(r"\s+", " ", etichetta), int(n), [x.group(1) for x in numeri], nudo, testa))
    return trovate


def _serie(trovate: List[tuple], righe: List[str]) -> List[List[tuple]]:
    """Raggruppa le righe in serie 1, 2, 3... con la stessa etichetta (senza il numero) vicine nel testo."""
    gruppi: Dict[str, List[List[tuple]]] = {}
    for t in trovate:
        # "Famiglie di 1 componente" e "Famiglie di 6 o più componenti" sono la stessa serie
        chiave = "__nudo__" if t[4] else re.sub(
            r"\d+|component\w*|occupant\w*|person\w*|resident\w*|\bo\s+pi[uù]\b|\be\s+oltre\b|\W", "", t[1].lower())
        serie_chiave = gruppi.setdefault(chiave, [])
        if serie_chiave and serie_chiave[-1][-1][2] < t[2] and t[0] - serie_chiave[-1][-1][0] <= 4:
            serie_chiave[-1].append(t)
        else:
            serie_chiave.append([t])
    valide = []
    for chiave, elenco in gruppi.items():
        for s in elenco:
            if len(s) < _MIN_RIGHE_SERIE or s[0][2] != 1:
                continue
            if chiave == "__nudo__":
                # numeri di componenti senza etichetta: serve un'intestazione che parli di componenti
                sopra = " ".join(righe[max(0, s[0][0] - 6):s[0][0]])
                if not _RE_INTESTAZIONE_DOM.search(sopra):
                    continue
            valide.append(s)
    return valide


def _colonne_serie(s: List[tuple], righe_testo: Optional[List[str]] = None) -> Optional[tuple]:
    """(colonna quota fissa o None, colonna quota variabile o None) per una serie, o None se ambigua."""
    conteggi: Dict[int, int] = {}
    for t in s:
        conteggi[len(t[3])] = conteggi.get(len(t[3]), 0) + 1
    n_col = max(conteggi, key=lambda k: (conteggi[k], k))
    righe = [t for t in s if len(t[3]) == n_col]
    if len(righe) < _MIN_RIGHE_SERIE:
        return None
    colonne = [[numero(t[3][c]) for t in righe] for c in range(n_col)]
    decimali = [min(_decimali(t[3][c]) for t in righe) for c in range(n_col)]
    comp = [t[2] for t in righe]

    def crescente(valori):
        return (all(v is not None for v in valori) and valori[-1] > valori[0]
                and all(b >= a * 0.97 for a, b in zip(valori, valori[1:])))

    cand_f = [c for c, v in enumerate(colonne) if crescente(v) and all(0.03 <= x <= 3.5 for x in v)
              and not all(float(x).is_integer() for x in v) and v != [float(x) for x in comp]]
    cand_v = [c for c, v in enumerate(colonne) if crescente(v) and all(5 <= x <= 1500 for x in v)]

    def proporzionali(a, b):
        r = [y / x for x, y in zip(colonne[a], colonne[b]) if x]
        return len(r) == len(colonne[a]) and max(r) - min(r) <= 0.01 * max(r)

    def migliore(cand):
        if not cand:
            return None
        top = max(decimali[c] for c in cand)
        primi = [c for c in cand if decimali[c] == top]
        # coefficiente Ka e quota fissa affiancati: la quota fissa è Ka per la tariffa al metro quadro, quindi
        # le due colonne sono proporzionali; nelle tabelle il coefficiente viene prima della tariffa
        if len(primi) == 2 and proporzionali(*primi):
            # due anni affiancati ("ANNO 2026 2025"): vale l'anno più recente, nell'ordine dell'intestazione;
            # altrimenti è coefficiente + tariffa e la tariffa viene dopo
            sopra = " ".join((righe_testo or [])[max(0, s[0][0] - 10):s[0][0]])
            anni = list(dict.fromkeys(re.findall(r"\b20[1-3]\d\b", sopra)))
            if len(anni) == 2:
                return primi[0] if anni[0] > anni[1] else primi[1]
            return primi[1]
        # più colonne con gli stessi decimali (es. Ka e quota fissa a 2 decimali, o due anni affiancati):
        # non si sa quale sia la tariffa
        return primi[0] if len(primi) == 1 else "ambigua"

    c_f, c_v = migliore(cand_f), migliore(cand_v)
    if "ambigua" in (c_f, c_v) or (c_f is None and c_v is None) or c_f == c_v:
        return None
    # solo la quota fissa: va bene se non può essere un coefficiente (almeno 3 decimali)
    if c_v is None and decimali[c_f] < 3:
        return None
    return c_f, c_v


def tariffe_domestiche_multicolonna(testo: str) -> List[Dict[str, Any]]:
    righe = [re.sub(r"\s+", " ", r).strip() for r in testo.splitlines()]
    risultati: List[Dict[str, Any]] = []
    for s in _serie(_righe_domestiche(righe), righe):
        scelta = _colonne_serie(s, righe)
        if not scelta:
            continue
        c_f, c_v = scelta
        n_col = len(max(s, key=lambda t: len(t[3]))[3])
        for _, etichetta, comp, numeri, _, testa in s:
            if c_f is not None and c_f >= len(numeri) or c_v is not None and c_v >= len(numeri):
                continue
            descrizione = testa if _RE_COMPONENTI.search(testa) else f"{testa} componenti"
            # "NUCLEO ABITATIVO RESIDENTE-NON RESIDENTE": stessa tariffa per tutti, non quella dei non residenti
            info = _classifica_riga(re.sub(r"resident[ei]\s*[-/e]+\s*non\s+resident[ei]", "", descrizione, flags=re.IGNORECASE),
                                    "domestica")
            if not info["tipo_utenza"]:
                continue
            risultati.append({
                **info, "descrizione": descrizione,
                "quota_fissa": numero(numeri[c_f]) if c_f is not None else "",
                "quota_fissa_raw": _raw(numeri[c_f]) if c_f is not None else "",
                "quota_variabile": numero(numeri[c_v]) if c_v is not None else "",
                "quota_variabile_raw": _raw(numeri[c_v]) if c_v is not None else "",
                "tariffa_totale": "",
            })
    return risultati


def tariffe_da_testo(testo: str) -> List[Dict[str, Any]]:
    # cifre spezzate dall'estrazione dopo il simbolo dell'euro: "€ 1 ,24187" -> "€ 1,24187", "€ 1 40,04251" -> "€ 140,04251"
    testo = re.sub(r"(€\s?\d{1,3}) (,\d)", r"\1\2", testo)
    testo = re.sub(r"(€\s?\d) (\d{1,2},\d{3,})", r"\1\2", testo)
    risultati = _tariffe_da_testo_due_importi(testo)
    # tariffe divise in due elenchi, prima la parte fissa e poi la parte variabile (un importo per riga)
    gia_lette = {(r["tipo_utenza"], r["componenti"], r["categoria_codice"]) for r in risultati}
    for r in tariffe_per_sezioni_quota(testo):
        if (r["tipo_utenza"], r["componenti"], r["categoria_codice"]) not in gia_lette:
            risultati.append(r)
    # le righe domestiche a più colonne servono solo dove la lettura a due importi non ha trovato
    # una tariffa plausibile per quel numero di componenti
    gia = {(r["tipo_utenza"], r["componenti"]) for r in risultati if r["tipo_utenza"].startswith("domestica") and plausibile(r)}
    for r in tariffe_domestiche_multicolonna(testo):
        if (r["tipo_utenza"], r["componenti"]) not in gia and plausibile(r):
            risultati.append(r)
    return risultati


_RE_SEZIONE_FISSA = re.compile(r"\b(?:parte|quota|tariff[ae])\s+fiss[ae]\b", flags=re.IGNORECASE)
_RE_SEZIONE_VARIABILE = re.compile(r"\b(?:parte|quota|tariff[ae])\s+variabil[ei]\b", flags=re.IGNORECASE)


def tariffe_per_sezioni_quota(testo: str) -> List[Dict[str, Any]]:
    """Tariffe scritte in due elenchi separati, con un solo importo per riga:
        PARTE FISSA                       PARTE VARIABILE
        a) una persona     0,23134        a) una persona     35,97566
        101 Musei, ...     0,43754        101 Musei, ...      1,13221
    Una voce vale solo se compare in entrambi gli elenchi (quota fissa e variabile)."""
    sezione = ""
    contesto = ""
    valori: Dict[tuple, Dict[str, Any]] = {}
    # righe lette prima di qualsiasi intestazione: se poi arriva "parte variabile" erano la parte fissa
    # (l'intestazione "PARTE FISSA" letta male dall'OCR)
    in_attesa: List[tuple] = []

    def registra(sez: str, info: Dict[str, Any], etichetta: str, importo: str) -> None:
        chiave = (info["tipo_utenza"], info["componenti"], info["categoria_codice"])
        rec = valori.setdefault(chiave, {**info, "descrizione": etichetta, "quota_fissa": "", "quota_fissa_raw": "",
                                         "quota_variabile": "", "quota_variabile_raw": "", "tariffa_totale": ""})
        if not rec[f"quota_{sez}_raw"]:  # la prima lettura vale (righe ripetute più avanti nel documento)
            rec[f"quota_{sez}"] = numero(importo)
            rec[f"quota_{sez}_raw"] = importo

    for riga in (re.sub(r"\s+", " ", r).strip() for r in testo.splitlines()):
        # un'intestazione è una riga corta ("PARTE FISSA", "Tariffa variabile utenze domestiche"),
        # non una frase della delibera che nomina la quota fissa
        corta = len(riga) <= 60 and not _RE_IMPORTO.search(riga)
        f = corta and _RE_SEZIONE_FISSA.search(riga)
        v = corta and _RE_SEZIONE_VARIABILE.search(riga)
        if f and not v:
            sezione, contesto = "fissa", ""
            in_attesa = []
        elif v and not f:
            if not sezione:
                for voce in in_attesa:
                    registra("fissa", *voce)
            sezione, contesto = "variabile", ""
            in_attesa = []
        if re.search(r"non\s+dom", riga, flags=re.IGNORECASE):
            contesto = "non_domestica"
        elif re.search(r"domestic", riga, flags=re.IGNORECASE):
            contesto = "domestica"
        if len(riga) > 110 and not _RE_IMPORTO.search(riga):
            in_attesa = []  # testo della delibera: le righe in attesa non erano un elenco di tariffe
            continue
        # importo letto dall'OCR senza la virgola in fondo alla riga: "0 68251", "010712"
        riga = re.sub(r"(?<![\d,.])0\s?(\d{4,6})\s*$", r"0,\1", riga)
        importi = _RE_IMPORTO.findall(riga)
        if len(importi) != 1:
            continue
        etichetta = re.split(r"€|\d{1,4},\d", riga)[0].strip(" :-.")
        etichetta = re.sub(r"^[a-h]\)\s*", "", etichetta)
        if not etichetta:
            continue
        if _RE_COMPONENTI.search(etichetta):
            info = _classifica_riga(etichetta, "domestica")
        elif contesto != "domestica" and _RE_CATEGORIA_TESTO.match(etichetta):
            info = _classifica_riga(etichetta, "non_domestica")
        else:
            continue
        if not info["tipo_utenza"] or not (info["componenti"] or info["categoria_codice"]):
            continue
        if sezione:
            registra(sezione, info, etichetta, importi[0])
        else:
            in_attesa.append((info, etichetta, importi[0]))
    return [r for r in valori.values() if r["quota_fissa_raw"] and r["quota_variabile_raw"]]


def _tariffe_da_testo_due_importi(testo: str) -> List[Dict[str, Any]]:
    risultati: List[Dict[str, Any]] = []
    sezione = ""
    visti: set = set()
    righe = [re.sub(r"\s+", " ", r).strip() for r in testo.splitlines()]
    for i, riga in enumerate(righe):
        if re.search(r"non[\s_]+domestic|attivit[aà]\s+produttiv|usi\s+non\s+domestic", riga, flags=re.IGNORECASE):
            sezione = "non_domestica"
        elif re.search(r"utenze[\s_]+domestiche|usi\s+domestici", riga, flags=re.IGNORECASE):
            sezione = "domestica"
        importi, totale = _importi_riga(riga)
        if len(importi) != 2:
            continue
        etichetta = re.split(r"€|\d{1,4},\d", riga)[0].strip(" :-")
        if not etichetta:
            continue
        if not _RE_COMPONENTI.search(etichetta) and sezione == "domestica":
            # etichetta spezzata su più righe ("... FINO A 1 COMPONENTE COMPRESI GLI" / "100" / "IMMOBILI ... 0,74 65,17"):
            # si guarda indietro fino a due righe senza importi
            for j in (i - 1, i - 2):
                if j >= 0 and not _RE_IMPORTO.search(righe[j]) and _RE_COMPONENTI.search(righe[j]):
                    etichetta = " ".join(righe[j:i] + [etichetta]).strip()
                    break
        if _RE_COMPONENTI.search(etichetta):
            info = _classifica_riga(etichetta, "domestica")
        elif sezione == "non_domestica" and _RE_CATEGORIA_TESTO.match(etichetta):
            info = _classifica_riga(etichetta, "non_domestica")
        else:
            continue
        if not info["tipo_utenza"]:
            continue
        chiave = (info["tipo_utenza"], info["componenti"], info["categoria_codice"], importi[0], importi[1])
        if chiave in visti:
            continue
        visti.add(chiave)
        risultati.append({
            **info, "descrizione": etichetta,
            "quota_fissa": numero(importi[0]), "quota_fissa_raw": importi[0],
            "quota_variabile": numero(importi[1]), "quota_variabile_raw": importi[1],
            "tariffa_totale": totale,
        })
    return risultati
