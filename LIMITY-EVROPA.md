# MotoCesta – rychlostní limity v datech

Stav 4. 12. 2026 (balíky D1, D2). Na každé silnici má aplikace ukázat limit, který tam platí: zapsaný v OpenStreetMap (OSM), jinak zákonný limit dané země. Žádný cizí kód, jen otevřená data OSM (ODbL, „© přispěvatelé OpenStreetMap“) a pravidla ze zákonů.

## 1. Kde co je
- **`config/countries.json`** – země dat. `limits: true` = země má ověřená zákonná pravidla a dostane dlaždice s limity. Dnes **18 zemí**: CZ, SK, PL, DE, AT, HU, SI, HR, CH, LI, IT, FR, ES, PT, AD, BE, NL, LU.
- **`config/limits.json`** – zákonné limity každé země (km/h) s citací zákona v poli `law` a popisem klíčů v `_info`. Čte ho jen sestavení dat, aplikace dostávají hotové dlaždice (pole `limit`, `signed`, `wet`, `times`).
- **`scripts/build.py`** – určení limitu úseku (`speed_limit`, `implied_limit`), **`scripts/region.py`** – sestavení jedné země, **`scripts/merge.py`** – spojení zemí a kontroly před nasazením.
- **`scripts/test_build.py`**, třída `CountryLimitTableTest` – tabulka **země × druh silnice → limit** pro všechny země s limity. Země s `limits: true` bez řádku v tabulce test nepustí.

## 2. Pořadí, jak se limit určí (každý úsek silnice)
1. **Zapsaný limit** `maxspeed` (u limitu jen pro jeden směr: jednosměrka svůj směr, jinak nižší z obou). `none` = bez limitu (německá dálnice), `signals` / `variable` = jen proměnné značky → bez limitu (i v `maxspeed:type` a v seznamu hodnot, např. `signals;130`).
2. **Druh limitu nebo zóna** (`maxspeed:type`, `source:maxspeed`, `zone:maxspeed`, `zone:traffic`, např. `CZ:urban`, `DE:zone30`, `BE-BRU:urban`) → číslo ze zóny nebo pravidlo země / regionu. Zapsaná obec na dálnici nebo silnici pro motorová vozidla: `urban_motorway` (CZ 80).
3. Bez zápisu **zákonný limit podle druhu silnice a obce**:
   - obec = plochy zástavby OSM (`landuse=residential/retail/commercial`, v CZ a SK i hustota budov), přechod se přitáhne ke značce obce do 400 m. Dálnice se podle zástavby za obec nepovažují; silnice pro motorová vozidla v zástavbě dostane `urban_motorway` (CZ 80).
   - dálnice `motorway`; silnice pro motorová vozidla `motorroad=yes` (ve FR, IT, ES a BE jen s oddělenými pásy, `motorroad_needs_dual`; v SI jen hitra cesta s ref H, `motorroad_ref`); oddělené pásy = jednosměrná část `trunk`/`primary` (u `motorroad=yes` i jiné třídy se zapsanými 2+ pruhy), ne nájezd ani kruhový objezd (`rural_dual`, v PL jen se 2+ pruhy); AD hlavní silnice `rural_main`; FR úsek se 2+ pruhy v jednom směru `rural_multilane` (podle `lanes:forward/backward`, bez nich jednosměrka 2+ pruhy nebo obousměrná 4+ pruhy; 3 pruhy bez směru ne); obytná zóna 20.
4. **Mokro a čas** – `maxspeed:conditional` a zákonné limity za deště (`wet`: FR, IT, LU), aplikace je použije, když prší.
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

## 4. Přidání země (např. Balkán)
1. Najít platné znění zákona v oficiálním zdroji státu, zapsat limity a citaci do `config/limits.json`.
2. Ověřit v OSM, jak země značí dálnice a rychlostní silnice (`motorway`, `trunk` + `motorroad`) – podle toho případně `motorroad_needs_dual`.
3. Přidat řádek do `CountryLimitTableTest.TABLE` a teprve pak `limits: true` v `countries.json`.
4. Pravidlo radarů v aplikacích (`RiderCountry`) musí být hotové dřív, než země přibude.

## 5. Kontrola kvality
- `meta.json` každé země: podíl úseků se zapsaným limitem, se zákonným a bez limitu (`limits`, `noneShare`). Nasazení se zastaví, když podíl úseků bez limitu vyskočí o víc než 5 bodů nebo počty prudce klesnou (`region.py` `sane`).
- Hlášení „Dočasný limit“ od jezdců v aplikacích.
