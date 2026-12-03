# Klíč Stadia Maps – výměna a pravidla (F-0514)

Klíč k výpočtu tras je v `config/app.json` (`routing.key`) a aplikace si ho stahuje z GitHub Pages.
Je tedy **veřejný**. To je vědomě přijaté riziko (F-0514, schváleno Julienem 2. 12. 2026): podmínky Stadie
proxy zakazují a klíč nejde omezit na aplikaci. Ochranu dělá tvrdý strop kreditů u Stadie a limity v aplikaci
(N6a: pauza po chybě, strop 300 dotazů za hodinu).

**Klíč nikdy nepiš do konverzace, e-mailu ani do jiného souboru.** Jen do `config/app.json` při vydání a do dashboardu Stadie.

## Pravidla

1. **Dva klíče:** jeden pro test a betu, druhý pro vydanou aplikaci. Zneužitý testovací klíč tak nevypne trasy všem.
2. **Doplatky vypnuté** (výchozí stav u Stadie). Tvrdý stop je jediný strop výdajů.
3. **Upozornění na spotřebu:** 50 %, 80 % a 95 % měsíčních kreditů, na e-mail, který čteš denně.
4. **Kontrola dashboardu:** v betě denně, potom jednou týdně.

## Kdy klíč vyměnit

- Upozornění na spotřebu přijde nečekaně brzy (např. 50 % v prvním týdnu měsíce).
- V dashboardu je skok spotřeby, který neodpovídá počtu jízd.
- Klíč unikl jinam než do `config.json` (např. do kódu nebo zprávy).
- Pravidelně jednou za rok.

## Postup výměny (bez nové verze aplikace)

Pořadí je důležité: **nejdřív nový klíč do aplikací, teprve potom zrušit starý.** Stadia doporučuje totéž.

1. **Dashboard Stadie → API Keys → vytvořit nový klíč.** Starý zatím nech platný.
2. **`config/app.json` → `routing.key` = nový klíč.** Nic jiného neměň (adresa `url`, `provider` a `fallback` zůstávají).
   Zkontroluj, že je soubor platný JSON (např. otevři ho na GitHubu – při chybě ho nezobrazí jako strom).
3. **Commit a push do `main` MC-II-data, pak ručně spusť zveřejnění.** Push sám nic nezveřejní (F-0682):
   `config.json` na GitHub Pages zveřejní jen workflow s daty. To běží samo jen podle plánu, jinak ho musíš spustit:
   github.com → MC-II-data → **Actions** → vlevo **Data MotoCesta** (do sloučení N0 „Data MotoCesta (CZ + SK)“,
   po něm „Data MotoCesta (Evropa)“) → **Run workflow** → větev `main` → **Run workflow** (volbu „Jen zkouška“ nezaškrtávej).
   Počkej na zelené dokončení celého běhu. Stará dávka ČR + SK trvá asi 20 minut, evropská dávka po N0 i několik hodin.
4. **Ověř zveřejnění:** otevři `config.json` na adrese GitHub Pages a zkontroluj, že je tam nový klíč.
   Teprve od této chvíle se počítá čekání v kroku 5.
5. **Počkej, než se nový klíč rozšíří:** aplikace čte `config.json` při každém spuštění.
   - Doporučeno **aspoň 3 dny** (většina jezdců aplikaci mezitím spustí znovu).
   - Verze s N6a (iOS 0.8.33+, Android 0.5.34+ – čísla upřesní vydání) si po odmítnutí klíče (HTTP 401) samy jednou znovu
     stáhnou `config.json` a s novým klíčem to zkusí znovu. U nich je výměna bezpečná i dřív.
   - Starší verze bez N6a nový klíč dostanou až po novém spuštění aplikace.
6. **Dashboard Stadie → zrušit starý klíč.**
7. **Další den zkontroluj dashboard:** spotřeba jde na nový klíč, starý má nulu.

## Když je klíč zneužitý (spotřeba rychle roste)

Krok 5 zkrať: nový klíč do `config.json` hned (kroky 2–4 včetně ručního spuštění workflow), starý zrušit **1 hodinu
po ověřeném zveřejnění v kroku 4**, ne po pushi – jinak by trasy přestaly fungovat všem jezdcům. Jezdci s aplikací N6a si po 401 klíč stáhnou
sami. U starších verzí může trasa do příštího spuštění aplikace selhat – to je menší škoda než vyčerpané kredity.
Pak napiš na support@stadiamaps.com (pomoc při zneužití sami nabízí).

## Co dělá aplikace (N6a), když klíč nefunguje

- **401:** jednou znovu načte `config.json`. Nový klíč → jeden nový pokus. Stejný klíč → dotazy na trasy pozastaví do restartu aplikace
  nebo do nového klíče. Jezdec vidí: „Trasy teď nejde spočítat. Zkus to prosím za chvíli.“
- **403:** pozastaví dotazy do restartu (nebo nového klíče).
- **429 (došly kredity / příliš mnoho dotazů):** pozastaví dotazy na 15 minut.
- Za jízdy zůstává původní trasa a navigace vede zpět na ni.
- Mapbox jako záloha jen když je v `config.json` `"fallback": "mapbox"`.

Podklad: `MC-Development/produktova-rada/MC-II-Stadia-N6-Readiness.md`, oddíl 6.2; plán N6a, oddíly 5–6.
