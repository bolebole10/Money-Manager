# Money-Manager

Lokalna aplikacija za osobne financije u Pythonu. Korisnik upiše što očekuje
(plaća zadnji radni dan u mjesecu, najam 5. u mjesecu, pretplate). Aplikacija
iz uvezenog bankovnog izvoda prepoznaje što se stvarno dogodilo i upozori kad
datum ili iznos odstupa ili kad očekivana stavka izostane. Projekcija stanja kreće
od stvarnog stanja računa, a dodaje stavke koje tek dolaze i procjenu promjenjivih
troškova. Svi podaci ostaju na korisnikovu računalu (SQLite).

Kolegij *Programiranje: skriptni jezici*, Tehnički fakultet u Rijeci, 2026./27.

## Brzo pokretanje

Potreban je samo Python 3.12 ili noviji. U mapi projekta:

```bash
python3 pokreni.py
```

Skripta sama stvori virtualno okruženje, instalira ovisnosti (prvi put oko minutu),
napravi probnu bazu `demo.db` s izvodima za zadnjih 6 mjeseci i otvori sučelje u
pregledniku (http://localhost:8501). Zaustavlja se s Ctrl+C. Na Windowsima: `python pokreni.py`.

```bash
python3 pokreni.py --novi-demo     # probni podaci ispočetka
python3 pokreni.py --baza moja.db  # druga baza, bez probnih podataka
python3 pokreni.py --testovi       # automatski testovi
```

## Instalacija (ručno)

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Korištenje

Nakon instalacije dostupna je naredba `fin` (iz virtualnog okruženja:
`.venv/bin/fin` ili nakon `source .venv/bin/activate` samo `fin`).
Podaci se spremaju u `~/.financije/financije.db`. Drugu bazu odabireš
opcijom `--db` ili varijablom `FINANCIJE_DB`.

```bash
# očekivane ponavljajuće stavke
fin stavka dodaj Plaća 1500 --pravilo last_workday --kategorija Plaća
fin stavka dodaj Najam -400 --pravilo monthly_day:5 --pomak next --kategorija Stanovanje
fin stavka dodaj Netflix -11,99 --pravilo monthly_day:15 --kategorija Pretplate
fin stavka dodaj "Osiguranje auta" -280 --pravilo yearly:3-14 --pomak next
fin stavka popis
fin stavka uredi 3 --iznos -13,99          # ili --neaktivna, --pravilo, --pomak...
fin stavka obrisi 3

# planirani jednokratni trošak
fin transakcija dodaj 20.12.2026. -120 "Božićni pokloni"

# stvarno stanje računa i projekcija
fin stanje 230,50
fin raspored --mjeseci 2                    # što dolazi i kada
fin projekcija --mjeseci 3                  # stanje po danima, kraj mjeseca, najniže stanje
fin projekcija --bez-zaostalih --bez-procjene
fin projekcija --stanje 500 --od 1.12.2026  # bez upisanog stanja
```

Projekcija kreće od zadnjeg stvarnog stanja: s uvezenog izvoda ili ručno upisanog.
Stavke koje su već plaćene, i one plaćene unaprijed, ne broje se ponovno, a ni
preskočene. Izostale i zakašnjele stavke ulaze na prvi dan s oznakom „zaostalo”,
jer je novac i dalje dužan ili očekivan. Promjenjivi troškovi (kategorije vrste
`variable`: hrana, gorivo, izlasci) procjenjuju se kao medijan zadnja 3 puna mjeseca
izvoda i raspoređuju jednako po danima. Uz očekivano stanje računaju se optimistično
(najjeftiniji mjesec) i pesimistično (najskuplji mjesec).

### Uvoz izvoda i razvrstavanje

```bash
fin uvoz izvod_studeni.csv                  # CSV ili XLSX; ponovni uvoz ne stvara duplikate
fin uvoz izvod.csv --zavrsno-stanje 812,40  # ako izvod nema stupac stanja
fin uvoz izvod.csv --format moja_banka.toml # izvod s drugačijim stupcima
fin izvodi                                  # popis uvezenih izvoda
fin transakcija popis --nerazvrstano
fin transakcija kategorija 42 Hrana --zapamti "PEKARA"   # promijeni i dodaj pravilo
fin pravilo dodaj "DM DROGERIE" Ostalo      # odmah razvrsta i postojeće
fin pravilo popis
fin kategorija dodaj Ljubimci --vrsta variable
```

Zadani format izvoda je CSV sa stupcima `datum;opis;iznos;stanje`, decimalnim
zarezom i datumima `03.11.2026.` ili `2026-11-03` (primjer: `data/primjer_izvod.csv`).
Stupac `stanje` nije obavezan. Zadnje stanje s izvoda postaje poznato stanje računa.
Izvod banke s drugim stupcima uvozi se uz malu TOML datoteku koja opisuje stupce,
bez promjene koda. Primjer s odvojenim stupcima isplata i uplata:
`data/formats/primjer_banka.toml` i `data/primjer_banka.csv`.

Transakcija dobiva kategoriju ponavljajuće stavke koju prepoznaje (`--prepoznaj`), inače
prvog pravila ključnih riječi koje odgovara opisu, inače „Nerazvrstano”. Nova baza
već ima pravila za česte trgovine i benzinske postaje.

### Usklađivanje i upozorenja

```bash
fin uskladi                       # mreža stavka × mjesec: ✓ u redu, ⚠ odstupa, ✗ izostalo...
fin uskladi --stavka 2            # pojedinosti jedne stavke (očekivano / stvarno)
fin upozorenja                    # „Najam za rujan 2026.: nije plaćeno (očekivano 07.09.)”
fin povezi 2 7.9.2026 115         # transakcija #115 je najam za rujan (drugi opis)
fin preskoci 3 15.11.2026         # Netflix pauziran u studenom, bez upozorenja
fin odvezi 2 7.9.2026             # poništi ručnu odluku
```

Aplikacija sama prepoznaje koje su se očekivane stavke dogodile na izvodu. Transakcija
mora imati isti predznak, opis mora sadržavati tekst za prepoznavanje (`--prepoznaj`),
a datum mora biti unutar 7 dana od očekivanog. Upozorava kad datum ili iznos odstupa
(uz toleranciju iznosa po stavci) i kad stavka izostane. Najam plaćen 7.12. jer je
5.12. subota nije odstupanje. Provjeravaju se samo razdoblja koja pokrivaju uvezeni
izvodi, a uvoz izvoda sam pokreće usklađivanje. Ručne odluke (`povezi`, `preskoci`)
imaju prednost i usklađivanje ih nikad ne mijenja.

### Probni podaci

```bash
fin --db demo.db demo
```

Naredba stvara bazu s 8 ponavljajućih stavki i izvodima za zadnjih 6 mjeseci (u mapi
`demo_izvodi/`) i uveze ih. U izvode su namjerno ubačena odstupanja koja usklađivanje
treba prepoznati: plaća jednom kasni 3 dana, Netflix poskupi, jedan mjesec izostane
najam, a u zadnjem mjesecu plaća. Isti `--seed` uvijek daje iste podatke.

### Sučelje u pregledniku

```bash
fin ui                     # ili: fin --db demo.db ui
```

Otvara lokalnu web stranicu (Streamlit, http://localhost:8501) nad istom bazom.
Kartice:
- **Pregled**: upozorenja (izostalo, odstupanja), stanje računa, graf projekcije s rasponom
  procjene i najnižim stanjem, prekidači za zaostale stavke i promjenjive troškove, idućih
  30 dana, stanje na kraju mjeseca i procjena po kategorijama
- **Očekivano**: ponavljajuće stavke i raspored
- **Usklađivanje**: mreža stavka × mjesec, upozorenja i pojedinosti svake stavke
- **Transakcije**: filtri po mjesecu, kategoriji i opisu, troškovi po kategorijama
- **Izvodi**: uvoz izvoda iz preglednika i popis uvezenih izvoda

Ovo je prva verzija. Dodavanje i uređivanje stavki te ručno povezivanje zasad idu kroz
terminal, a izvještaji dolaze u kasnijim milestoneima. Sučelje samo poziva funkcije jezgre.

### Zapis pravila

Zapis pravila: `monthly_day:5`, `last_workday`, `nth_workday:1`,
`weekly:2:2026-01-09` (svaka 2 tjedna od datuma), `yearly:3-14` (14.3.).
Pomak za neradne dane: `--pomak none|next|prev`.

Pomoć za svaku naredbu: `fin --help`, `fin stavka dodaj --help`...

## Testovi

```bash
.venv/bin/pytest
```

Ako je u ljusci učitan ROS (varijabla `PYTHONPATH` pokazuje na `/opt/ros/...`),
njegovi pytest dodaci ruše pokretanje. Testove tada pokreni s
`env -u PYTHONPATH .venv/bin/pytest`.

## Struktura

```
financije/core/      jezgra, sva logika, ne ovisi o sučelju
  money.py           iznosi u centima, hrvatski zapis (1.234,56 €)
  calendar_hr.py     hrvatski praznici (i Uskrs), radni dani
  models.py          model podataka
  recurrence.py      pravila ponavljanja → datumi pojavljivanja
  storage.py         SQLite pohrana
  importer.py        uvoz izvoda (CSV, XLSX), deduplikacija
  categorize.py      razvrstavanje po pravilima ključnih riječi
  reconcile.py       usklađivanje očekivanog i stvarnog, upozorenja
  variable.py        procjena promjenjivih troškova
  projection.py      projekcija stanja (tri crte: očekivano, optimistično, pesimistično)
  forecast.py        povezuje usklađivanje, procjenu i projekciju
  sample_data.py     generator probnih podataka (fin demo)
financije/formats/   ugrađeni formati izvoda (TOML)
financije/cli.py     terminalsko sučelje `fin` (Typer + Rich), i kao `python -m financije`
financije/ui/app.py  sučelje u pregledniku (Streamlit), `fin ui`
tests/               pytest testovi za svaki modul jezgre
data/                primjeri izvoda i formata
docs/superpowers/    dizajn aplikacije i planovi rada
pokreni.py           pokretanje cijele aplikacije jednom naredbom
```

## Stanje po milestoneima

| KT | Milestone | Stanje |
|---|---|---|
| II. | **M1** Jezgra: model podataka, pohrana, pravila ponavljanja | ✅ |
| II. | **M2** Osnovna projekcija stanja i terminalsko sučelje `fin` | ✅ |
| III. | **M3** Uvoz izvoda, generator probnih podataka, razvrstavanje | ✅ |
| III. | **M4** Usklađivanje očekivanog i stvarnog, upozorenja | ✅ |
| III. | **M5** Projekcija od stvarnog stanja s procjenom promjenjivih troškova | ✅ |
| IV. | **M6** Sučelje u Streamlitu | prva verzija (pregled, transakcije, uvoz) |
| IV. | **M7** Izvještaji s grafovima, izvoz, dokumentacija | planirano |

Detaljan dizajn: [`docs/superpowers/specs/2026-11-27-financije-design.md`](docs/superpowers/specs/2026-11-27-financije-design.md)

### Pravila ponavljanja (M1)

| Pravilo | Primjer |
|---|---|
| N-ti dan u mjesecu | najam 5. u mjesecu; „31.” u veljači postaje 28./29. |
| zadnji radni dan u mjesecu | plaća |
| N-ti radni dan u mjesecu | |
| svakih N tjedana od datuma | dvotjedna plaća |
| godišnje | osiguranje 14.3.; 29.2. u neprijestupnoj godini postaje 28.2. |

Ako datum padne na vikend ili praznik, stavka se može pomaknuti na sljedeći ili
prethodni radni dan (npr. najam za 5.12.2026., subota, dospijeva 7.12.).
