# MotoCesta – rychlostní limity v datech

Stav 28. 12. 2026 (balíky D1, D2, P47-F). Na každé silnici má aplikace ukázat limit, který tam platí: zapsaný v OpenStreetMap (OSM), jinak zákonný limit dané země. Žádný cizí kód, jen otevřená data OSM (ODbL, „© přispěvatelé OpenStreetMap“) a pravidla ze zákonů.

## 1. Kde co je
- **`config/countries.json`** – země dat. `limits: true` = země má ověřená zákonná pravidla a dostane dlaždice s limity. Dnes **18 zemí**: CZ, SK, PL, DE, AT, HU, SI, HR, CH, LI, IT, FR, ES, PT, AD, BE, NL, LU.
- **`config/limits.json`** – zákonné limity každé země (km/h) s citací zákona v poli `law` a popisem klíčů v `_info`. Čte ho jen sestavení dat, aplikace dostávají hotové dlaždice (pole `limit`, `signed`, `wet`, `times`).
- **`scripts/build.py`** – určení limitu úseku (`speed_limit`, `implied_limit`), **`scripts/region.py`** – sestavení jedné země, **`scripts/merge.py`** – spojení zemí a kontroly před nasazením.
- **`scripts/test_build.py`**, třída `CountryLimitTableTest` – tabulka **země × druh silnice → limit** pro všechny země s limity. Země s `limits: true` bez řádku v tabulce test nepustí.

## 2. Pořadí, jak se limit určí (každý úsek silnice)
1. **Zapsaný limit** `maxspeed` (u limitu jen pro jeden směr: jednosměrka svůj směr, jinak nižší z obou). `none` = bez limitu (německá dálnice), `signals` / `variable` = jen proměnné značky → bez limitu (i v `maxspeed:type` a v seznamu hodnot, např. `signals;130`). Díl dálnice bez čísla říká proč v poli `noLimit` (Z-034): `variable` = proměnné značky (i `maxspeed:variable`, mají přednost před `none`), `none` = výslovně bez obecného limitu, a to jen v zemi bez zákonného limitu na dálnici a bez podmínky, kterou neumíme přečíst; bez pole = nevíme.
2. **Druh limitu nebo zóna** (`maxspeed:type`, `source:maxspeed`, `zone:maxspeed`, `zone:traffic`, např. `CZ:urban`, `DE:zone30`, `BE-BRU:urban`) → číslo ze zóny nebo pravidlo země / regionu. Zapsaná obec na dálnici nebo silnici pro motorová vozidla: `urban_motorway` (CZ 80).
3. Bez zápisu **zákonný limit podle druhu silnice a obce**:
   - obec = plochy zástavby OSM (`landuse=residential/retail/commercial`, v CZ, SK, HR, HU a SI i hustota budov; v DE, AT a PL hustota budov jen u značky obce do 200 m, F-0618; ne u `motorroad=yes`, `trunk_link` a jednosměrného `trunk`, ty domy jen míjejí, kruhový objezd na nich ano), přechod se přitáhne ke značce obce do 400 m, jedna značka posune jen nejbližší přechod, celý úsek obce tedy nesmaže (F-1316). Dálnice se podle zástavby za obec nepovažují; silnice pro motorová vozidla v zástavbě dostane `urban_motorway` (CZ 80).
   - dálnice `motorway`; silnice pro motorová vozidla `motorroad=yes` (ve FR, IT, ES a BE jen s oddělenými pásy, `motorroad_needs_dual`; v SI jen hitra cesta s ref H, `motorroad_ref`); oddělené pásy = jednosměrná část `trunk`/`primary` (u `motorroad=yes` i jiné třídy se zapsanými 2+ pruhy), ne nájezd ani kruhový objezd (`rural_dual`, v PL jen se 2+ pruhy); AD hlavní silnice `rural_main`; FR úsek se 2+ pruhy v jednom směru `rural_multilane` (podle `lanes:forward/backward`, bez nich jednosměrka 2+ pruhy nebo obousměrná 4+ pruhy; 3 pruhy bez směru ne); obytná zóna 20.
4. **Mokro a čas** – `maxspeed:conditional` a zákonné limity za deště (`wet`: FR, IT, LU), aplikace je použije, když prší. Čte se `wet` a časy dne, i víc za den (každý zvlášť v `times`). Dny v týdnu jdou do `timesDays`, jen když je limit nižší než běžný (F-0620, popis v oddílu 6). Sezóny a svátky se nečtou, jen se počítají.
5. **Regiony** – `regions` (Belgie: Flandry, Valonsko, Brusel) podle hranic OSM `ISO3166-2`.

## 3. Ověřené zákony (4. 12. 2026, oficiální zdroje)
| Země | obec | mimo obec | rychl. silnice | dálnice | zákon |
|---|---|---|---|---|---|
| CZ | 50 (dálnice a silnice pro mot. vozidla v obci 80) | 90 | 110 | 130 | 361/2000 Sb. § 18 odst. 3, 4 |
| SK | 50 | 90 | 90 | 130 | 8/2009 Z. z. § 16 ods. 2, 4 |
| PL | 50 | 90 (2 pásy, 2+ pruhy 100) | 100 / 2 pásy 120 | 140 | PoRD art. 20 ust. 1, 3 |
| FR | 50 | 80 (2+ pruhy v jednom směru 90, 2 pásy 110) | 110 jen 2 pásy | 130 | Code de la route R413-2 |
| IT | 50 | 90 (i 2 pásy bez značky) | 110 jen 2 pásy (značená extraurbana principale = `motorroad`) | 130 | CdS art. 2 c. 3, art. 142 |
| ES | 30 (víc pruhů 50) | 90 | 120 jen 2 pásy | 120 | RGC art. 48, 50 |
| BE | 50 (Brusel 30) | Flandry 70, Valonsko 90, Brusel 70 | 120 jen 2 pásy | 120 | Code de la route art. 11 (regionální znění) |
| SI | 50 | 90 | 110 jen hitra cesta (ref H…), jiná rychlostní 90 | 130 | ZPrCP čl. 46 odst. 3 |
| HR | 50 | 90 | 110 (brza cesta) | 130 | ZSPC čl. 53, 54 |
| AD | 50 | 60, hlavní silnice CG 90 | – | – | Llei 12/2021 art. 8 |

Ostatní (DE, AT, HU, CH, LI, PT, NL, LU) podle `limits.json`, kontrola Odborné skupiny `speed-data` 3. 12. 2026. Začínající řidiči ve FR a IT mají nižší limity, data je zatím nerozlišují (`_info`).

### Značky obce (F-0618)
Většina značek má v OSM `traffic_sign=city_limit`. Kódy podle zemí jsou v `config/countries.json` (`townSigns`), ověřeno 28. 12. 2026:
| Země | začátek | konec | zdroj |
|---|---|---|---|
| DE | `DE:310` | `DE:311` | StVO § 3 odst. 3, příloha 3 k § 42 (gesetze-im-internet.de) |
| AT | `AT:53.17a` Ortstafel | `AT:53.17b` Ortsende | StVO 1960 § 53 odst. 1 bod 17a, 17b, § 2 odst. 1 bod 15 (RIS) |
| PL | `PL:D-42` obszar zabudowany | `PL:D-43` | rozporządzenie w sprawie znaków i sygnałów drogowych § 58 ust. 3 (Dz.U. 2019 poz. 2310) |

V Polsku bývá `city_limit` i cedule s názvem místa E-17a (§ 66), která limit nemění. Proto se vždy vyžadují i budovy.

## 4. Přidání země (např. Balkán)
1. Najít platné znění zákona v oficiálním zdroji státu, zapsat limity a citaci do `config/limits.json`.
2. Ověřit v OSM, jak země značí dálnice a rychlostní silnice (`motorway`, `trunk` + `motorroad`) – podle toho případně `motorroad_needs_dual`.
3. Přidat řádek do `CountryLimitTableTest.TABLE` a teprve pak `limits: true` v `countries.json`.
4. Pravidlo radarů v aplikacích (`RiderCountry`) musí být hotové dřív, než země přibude.

## 5. Kontrola kvality
- `meta.json` každé země: podíl úseků se zapsaným limitem, se zákonným a bez limitu (`limits`, `noneShare`), dálnice bez čísla podle důvodu (`noLimit`), nepřečtené podmínky (`conditionalUnread`) a počet značek obcí (`citySigns`). Nasazení se zastaví, když podíl úseků bez limitu vyskočí o víc než 5 bodů nebo počty prudce klesnou (`region.py` `sane`).
- Hlášení „Dočasný limit“ od jezdců v aplikacích.

## 6. Pole `noLimit` a `timesDays` pro aplikace (P47-F)
Obě jsou v dílu silnice (`roads/<x>_<y>.bin`), obě nepovinná. Verze, které je neznají, je přeskočí a chovají se jako dřív.
```json
{"id": 1, "kind": "motorway", "limit": null, "oneway": 1, "noLimit": "none"}
{"id": 2, "kind": "secondary", "limit": 50, "signed": true, "oneway": 0,
 "timesDays": [{"limit": 30, "days": "1111100", "hours": "07:00-17:00"}]}
```
**`noLimit`** je jen u `motorway` a `motorway_link` a jen když je `limit` prázdný:
- `"none"` = výslovně bez obecného limitu (německá dálnice). Jen tady smí aplikace ukázat „bez omezení“, a to jen když zrovna neplatí `times`, `timesDays` ani `wet` (viz výsledný limit níže).
- `"variable"` = limit ukazují světelné značky. Nikdy neukazovat jako „bez omezení“.
- pole chybí nebo má jinou hodnotu = nevíme.

**`timesDays`** = limit v určité dny:
- `days`: 7 znaků, pondělí až neděle, `1` = platí. `hours`: `HH:MM-HH:MM`, konec už neplatí, celý den = `00:00-24:00`.
- Čas přes půlnoc (`22:00-06:00`) patří ke dni, kdy začal: v sobotu ve 2:00 platí záznam s pátkem.
- Den a čas podle místního času silnice.
- Záznam v `timesDays` je vždy nižší než `limit`, nebo je `limit` prázdný. Svátky a prázdniny data neznají, i tehdy se ukáže nižší limit.
- **Výsledný limit (F-1317) = nejnižší číslo ze všech limitů, které právě platí:** `limit`, všechny platné záznamy `times`, všechny platné záznamy `timesDays` a za deště `wet`. Jedinou výjimkou je `times` vyšší než `limit` (v noci 50 místo 30): v tu dobu nahrazuje `limit`, `wet` a `timesDays` ho ale dál mohou snížit. Žádný z nich nemá přednost jen proto, že je v datech první.
- „Bez omezení“ (`noLimit` = `"none"`) ukázat, jen když neplatí žádný z těchto limitů. Příklad: 130 ve dne a 80 za mokra → ve dne za deště 80, v noci za sucha „bez omezení“, v noci za deště 80.

Mezipaměť silnic v iPhonu ukládá jen pole, která aplikace zná: s novou verzí je potřeba zvýšit `cacheRule`.
