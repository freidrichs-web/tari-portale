# tari-portale

Atti degli "altri tributi" comunali (TARI, imposta di soggiorno, canone unico, ...) pubblicati dal Dipartimento delle Finanze (MEF), per comune e anno.

## Dati prodotti (`export_tari/<anno>/`)

Formato di tutti i CSV: UTF-8, separatore `;`.

- `link_delibere_tari_<anno>.csv`: una delibera per riga, con tributo, numero e date, e i link al documento (`url_documento`), alla variante AM e agli allegati (`url_allegato_at1`..`at3`, eventuali successivi in `altri_allegati`).
- `link_regolamenti_tari_<anno>.csv`: stessa struttura per i regolamenti.
- `tariffe_tari_<anno>.csv`: tariffe TARI lette dalle delibere (documento e allegati), una riga per voce:
  - `tipo_utenza`: `domestica` (con `componenti` = numero di componenti), `domestica_agevolata` (riduzioni: compostaggio, AIRE, ...), `domestica_pertinenza`, `domestica_non_residenti`, `non_domestica` (con `categoria_codice`).
  - `quota_fissa` in euro al m² (`unita_quota_fissa = euro_mq`); `quota_variabile` in euro l'anno per le utenze domestiche (`euro_anno`) e in euro al m² per le non domestiche (`euro_mq`).
  - I numeri usano il punto (`0.2726`); le colonne `_raw` hanno il valore come scritto nella delibera (`0,2726`).
  - `modalita_estrazione`: `tabella` (tabella del PDF), `testo` (righe di testo), `ocr_tabella` (tabella ricostruita da una scansione) o `ocr` (righe di testo di una scansione), in ordine di affidabilità.
  - Scansioni (`ocr_tari.py`): una lettura veloce di tutte le pagine scansionate (fino a 40) trova quelle con le tariffe e quelle girate in orizzontale; le migliori 8 vengono raddrizzate, ripulite dalle linee della tabella e lette a 300 dpi, ricostruendo righe e colonne dalla posizione delle parole.
  - Vengono scartati i valori fuori scala (domestiche: quota fissa 0,03-3,5 €/m², quota variabile 5-1500 €/anno) e le serie lette da colonne sbagliate (numeri progressivi, numero di componenti, valori tutti interi). `serie_principale` = `si` indica, per ogni numero di componenti, la tariffa che continua la serie crescente 1→6 componenti: è quella da usare; le altre (`no`) sono letture alternative o tariffe di casi particolari.
- `riepilogo_tariffe_tari_<anno>.csv`: una riga per delibera TARI elaborata, con link, esito e numero di tariffe trovate. `stato_estrazione`:
  - `ok`: tariffe lette;
  - `conferma_anno_precedente`: la delibera conferma tariffe già approvate (sono quelle dell'anno in `anno_tariffe_confermate`);
  - `tariffe_inapplicabili`: il MEF segnala che la delibera è arrivata oltre il termine; valgono le tariffe dell'anno precedente (`anno_tariffe_confermate`);
  - `tariffa_corrispettiva`: TARI puntuale applicata e riscossa dal gestore, le tariffe non sono nella delibera comunale;
  - `nessuna_tariffa_riconosciuta`: il lettore non ha trovato tariffe.

  `nota_mef`: la nota che il MEF associa all'atto (es. "TARIFFE INAPPLICABILI PER L'ANNO 2026", "TARIFFA CORRISPETTIVA"). `versione_lettore`: versione del lettore che l'ha elaborata; quando il lettore migliora, le delibere lette con una versione precedente vengono rilette in automatico. Un comune può avere più delibere TARI nello stesso anno (tariffe, scadenze, agevolazioni): solo alcune contengono le tariffe.

## Serie storica (`export_tari/serie/tari_domestiche_comuni.csv`)

Per i grafici: una riga per comune, anno e numero di componenti (1-6) con le tariffe domestiche valide in quell'anno (`quota_fissa`, `quota_variabile`, `spesa_annua_80mq` = quota fissa × 80 m² + quota variabile, senza TEFA e riduzioni) e la loro `origine`: `delibera`, `conferma`, `inapplicabili` (vale l'anno prima), `ultimo_anno_disponibile` (nessuna delibera utile: ultime tariffe note, al massimo di 3 anni prima) o `corrispettiva` (tariffe del gestore, assenti). `anno_tariffe` è l'anno da cui vengono le tariffe. Si rigenera a ogni aggiornamento (`serie_tari.py`).

## Diagnosi

`diagnosi_tari.py` (workflow `Diagnosi delibere TARI senza tariffe`, a mano) scarica un campione di delibere senza tariffe lette e registra in `diagnosi/` il motivo probabile: pagine oltre i limiti del lettore, scansioni, tabelle o testo in un formato non riconosciuto.

`indici_tari_csv/` contiene gli indici scaricati dal MEF; `manifest_tari/<anno>.json` tiene traccia degli atti già risolti (un file per anno).

## Aggiornamento (automatico)

Il workflow `Aggiorna TARI e altri tributi` gira ogni giorno da solo. Lo storico dal 2014 è già scaricato, quindi controlla gli indici solo dell'anno in corso e del prossimo (nel 2026: 2026 e 2027; dal 2027: 2027 e 2028), aggiunge gli atti nuovi e ne legge le tariffe. Gli anni passati vengono ripresi solo per rileggere le delibere elaborate con una versione precedente del lettore, così anche lo storico usato per i grafici resta allineato. Per ricontrollare gli indici di tutti gli anni: Run workflow con "storico completo". I PDF vengono scaricati, letti e subito eliminati: nella repo restano solo i CSV. Al massimo 300 minuti al giorno se la repo è pubblica, 50 se è privata (lo rileva da solo).

## TEFA (addizionale provinciale sulla TARI)

Il TEFA (tributo per l'esercizio delle funzioni di tutela, protezione e igiene dell'ambiente, art. 19 D.Lgs. 504/1992) è una percentuale che si aggiunge alla TARI, decisa da ogni provincia o città metropolitana (tra 0 e 5%; 5% se non ne delibera una diversa).

- `export_tari/tefa/atti_tefa.csv`: atti TEFA pubblicati dal MEF (Tributi provinciali), con provincia, anno, numero e data dell'atto, link al documento e `misura_percento` letta dal PDF (`modalita_estrazione`: `testo` o `ocr`).
- `export_tari/tefa/tefa_province.csv`: misura per provincia e anno dal 2021: dalla delibera dell'anno, dall'ultima delibera precedente (confermata) oppure `5` predefinita se la provincia non ha pubblicato delibere.

Per le province sarde istituite dal 2025 il MEF pubblica gli atti nella sezione della vecchia provincia (es. Gallura Nord-Est Sardegna e Città metropolitana di Sassari sotto Sassari). Il workflow `Aggiorna TEFA` gira ogni domenica; i PDF non vengono conservati.

In `tefa_province.csv` la colonna `da_verificare` vale `si` quando la misura letta automaticamente dal PDF della delibera è diversa sia dall'anno precedente sia dal successivo: va controllata sul documento indicato in `url_documento`.
