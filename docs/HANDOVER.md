# Handover: arbejdspakker og kontrakter

Dette dokument er kontrakten mellem arbejdspakkerne (WP). Hver WP ejer bestemte filer og må kun
ændre dem. Har du brug for en ændring i en fil, du ikke ejer, så skriv det i din slutrapport i
stedet for at lave den.

## Faste regler for alle WP

0. **Produkt til alle.** Pantry er en pakke, som hver bruger selv installerer og hoster. Intet må
   være skræddersyet til én husstand: defaults er generiske, og alt husstandsspecifikt er
   konfiguration eller data.
1. **Offentligt repo.** Ingen private oplysninger i kode, tests, docs eller commits: ingen rigtige
   ordre-id'er, beløb, navne, adresser, hostnavne, tailnet-navne eller e-mails. Brug generiske
   eksempler ("Letmælk", "6 portioner bolognese i fryseren").
2. **MCP SDK 2.x.** `from mcp.server.mcpserver import MCPServer`. `FastMCP` findes ikke længere.
   Tools registreres med `@server.tool()` på en funktion med typede argumenter og docstring.
3. **Lag.** Forretningslogik i `src/pantry_mcp/services/*.py` som rene funktioner med
   `conn: sqlite3.Connection` som første argument. Tools i `src/pantry_mcp/tools/*.py` er tynde
   og pakkes med `@guarded`. `server.py` ændres ikke.
4. **Tid.** Brug altid `pantry_mcp.clock.now()` / `today()` / `iso()`. Aldrig `datetime.now()`.
5. **Svarformat.** Brug `domain.ok(...)`. Tvetydigt navn: `raise Ambiguous(query, candidates)`.
   Forventet fejl: `raise PantryError("besked på dansk")`. Mængder i tools har typen
   `tools.Quantity` eller `tools.PositiveQuantity`, som tager decimalkomma ("2,5"). `@guarded`
   validerer selv argumenterne, så et forkert argument giver `status: error` på dansk.
6. **Skrivende tools** tager `dry_run: bool = False` og returnerer de berørte varer efter
   ændringen (ved `dry_run` som de ville se ud). Ved `dry_run` skrives intet: kør i en
   transaktion og `ROLLBACK`, eller beregn uden at skrive.
7. **Hændelseslog.** Hver ændring af `stock_items.quantity`, `location_id` eller `status` skriver
   en række i `stock_events` i samme transaktion. Loggen er append-only (triggers håndhæver det).
8. **Transaktioner.** Forbindelsen kører i autocommit (`isolation_level=None`). Brug
   `services.tx.transaction(conn)` (WP1 leverer den) til flertrinsskrivninger.
9. **Tests.** pytest i `tests/test_<modul>.py`. Brug fixturerne `conn`, `server` og
   `frozen_now` fra `tests/conftest.py`. Test adfærd gennem services og mindst én test pr. tool
   gennem `await server.call_tool(...)`. `uv run pytest` og `uv run ruff check` skal være grønne.
10. **Sprog.** Docstrings, tool-beskrivelser og fejlbeskeder på dansk. Identifikatorer på engelsk.
11. **Commits.** Små commits på din egen branch. Afslut beskeden med
    `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Push ikke.

## Fælles visning af en vare

Alle tools, der returnerer lagervarer, bruger `services.stock.stock_view(conn, stock_item_id)`:

```python
{
  "id": 12, "product_id": 3, "product": "Letmælk 1,5% øko.", "brand": None, "category": "Mejeri",
  "location": "Køleskab", "location_kind": "fridge",
  "quantity": 1.0, "unit": "stk", "reserved": 0.0, "available": 1.0,
  "best_before": "2026-12-12", "best_before_estimated": True, "days_left": 5,
  "unconfirmed": False, "last_confirmed_at": "2026-12-07T12:00:00+01:00",
  "label_code": None, "note": None, "status": "active",
}
```

`reserved` = sum af `meal_ingredients.planned_quantity` for retter med status `planned`, der
peger på varen. `unconfirmed` = `last_confirmed_at` ældre end `CONFIRM_WINDOW_DAYS[kind]`.

## Produktmatching

`services.matching.resolve_product(conn, *, name=None, product_ref=None, source=None, ean=None,
create=False, defaults=None) -> int` (WP1). Rækkefølge:

1. `store_ref`-alias `f"{source}:{product_ref}"`, hvis begge er givet.
2. EAN (`products.ean` eller alias `kind='ean'`).
3. Eksakt navn (case-insensitivt) på `products.name` eller alias `kind='name'`.
4. FTS5 i `product_search` med præfikssøgning på hvert ord. Flere hit: `raise Ambiguous` med op
   til 5 kandidater `{product_id, name, brand, in_stock}`. Ét hit vinder, når hvert ord i navnet
   er et helt ord i hittets navn ("kokosmælk" → "Kokosmælk 17-19% øko."). Er ordet kun et præfiks
   ("æg" → "Æggenudler"), vinder hittet kun uden `create`. Med `create=True` går opslaget videre
   til trin 5.
5. Intet hit: opret produktet, hvis `create=True`, ellers `PantryError`.

Når et produkt matches eller oprettes med `product_ref`/`ean`, gemmes aliaset, så næste match er
direkte. Det samme gælder et nyt navn, der blev matchet via FTS med hele ord. Et præfikshit gemmes
aldrig som alias.

---

## Bølge 1 (parallelt)

### WP1 · Lagerkerne

Ejer: `services/stock.py`, `services/matching.py`, `services/tx.py`, `tools/stock.py`,
`tests/test_stock.py`, `tests/test_matching.py`.

Services:
- `transaction(conn)`: contextmanager med `BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK`. Understøtter
  `dry_run=True`, der altid ruller tilbage.
- `resolve_location(conn, ref: str | int) -> sqlite3.Row`: id, navn (case-insensitivt) eller
  præfiks ("køl", "frys"). Ukendt: `PantryError` med listen over zoner.
- `stock_view`, `list_locations`, `list_stock`, `search_stock`, `get_expiring`.
- `add_stock(conn, items, *, source, actor=None, dry_run=False)`. Hver vare:
  `{name, quantity, unit?, location, best_before?, product_ref?, source_ref?, ean?, category?,
  label?: bool, note?}`. Uden `best_before` sættes `today + default_shelf_life_days` med
  `best_before_estimated=1`. Holdbarheden vælges først fra produktet. Ellers får fryseren altid 90 dage; kategoridage bruges kun i køl, og andre zoner bruger zonens standard. Kategorier uden holdbarhedsestimat (fx kolonial og husholdning) får ingen dato. `label=True`
  giver en `label_code` som `F-001`. Bogstavet følger zonetypen (F fryser, K køl, S skab, L lager), og
  nummeret er løbende pr. bogstav.
- `consume_stock(conn, ref, amount, *, location=None, dry_run=False)`. `ref` er et stock_item-id,
  en label_code eller et navn. `amount` er et tal eller en grov værdi fra `COARSE_AMOUNTS`
  (brøkdel af den nuværende mængde). Ved 0 tilbage bliver status `consumed`. Matcher et navn
  flere aktive varer, bruges den med tidligst `best_before` (FIFO), medmindre de ligger i
  forskellige zoner, og `location` ikke er givet: så `Ambiguous`. Et navn slås op med eksakt navn
  og derefter FTS, aldrig delstreng (kun `search_stock` bruger delstreng). Det første lag med
  produkthit afgør: er produktet udsolgt, er svaret en fejl, ikke en anden vare. Det samme gælder
  `adjust_stock`, `move_stock`, `discard_stock` og opskrifternes opslag.
- `adjust_stock(conn, ref, quantity, *, dry_run=False)`: sætter mængden og `last_confirmed_at`.
  Kaldes også med uændret mængde for at bekræfte.
- `move_stock(conn, ref, to_location, *, quantity=None, dry_run=False)`: delvis flytning
  splitter varen i to rækker. Holdbarhed: til fryser sættes `best_before = today + 90`
  (estimat). Fra fryser til køl/skab sættes `today + 2` (estimat).
- `discard_stock(conn, ref, *, reason, amount=None, dry_run=False)`: madspild med årsag i
  `stock_events.reason`.
- `replay_quantity(conn, stock_item_id) -> float`: summen af `delta` i loggen. En test viser,
  at den altid er lig `stock_items.quantity` efter en vilkårlig serie operationer.

Tools (navne er faste): `list_locations`, `list_stock`, `search_stock`, `get_expiring`,
`set_best_before`, `add_stock`, `consume_stock`, `adjust_stock`, `move_stock`, `discard_stock`.

Accept: Claude kan tilføje "6 portioner bolognese i fryseren" og svare på "hvad har vi i
fryseren?" gennem tools. Testen gør præcis det via `server.call_tool`.

### WP2 · Transport, drift og CI

Ejer: `src/pantry_mcp/app.py`, `src/pantry_mcp/cli.py`, `Dockerfile`, `.dockerignore`,
`deploy/**`, `.github/workflows/**`, `tests/test_app.py`.

- `app.py`: `create_app(settings) -> FastAPI` og `run(settings)`. Monterer MCP Streamable HTTP
  på `/mcp` (`server.streamable_http_app()`; husk at køre session manager i appens lifespan).
  `/healthz` svarer `{"status":"ok","schema_version":N}`. REST-API'et `/api/v1` ligger i `api.py`
  som tynde wrappers over de samme services som tools.
- Auth: `/mcp` og `/api/v1/*` kræver `Authorization: Bearer $PANTRY_TOKEN`, når et token er
  sat. Uden token kun tilladt, hvis `host` er `127.0.0.1`. Ellers nægter `run` at starte med en
  klar besked. `/healthz` er åben. OAuth 2.1 kommer i fase 3.
- `cli.py`: `pantry-mcp` (stdio), `pantry-mcp serve` (HTTP). Brug `argparse`, så WP3 kan
  tilføje underkommandoen `import-baseline`.
- `Dockerfile`: `python:3.12-slim` + uv, ikke-root bruger, `PANTRY_DB=/data/pantry.db`,
  `HEALTHCHECK` mod `/healthz`, `CMD ["pantry-mcp","serve"]`.
- `deploy/compose.yaml` med Tailscale-sidecar som i scopet, `deploy/serve.json` (HTTPS 443 →
  127.0.0.1:8000), `deploy/.env.example` med pladsholdere. Ingen rigtige værdier.
- `.github/workflows/ci.yml`: uv, ruff, pytest på push og PR på Python 3.12 og 3.13. Docker-imaget
  bygges til linux/amd64 og linux/arm64 (QEMU), startes og skal svare ok på `/healthz`. Actions og
  base-images er pinnet til SHA og digest, og Dependabot opdaterer dem. I release venter PyPI på
  Docker, fordi en version kun kan udgives én gang på PyPI.
- Logs: struktureret JSON til stdout. Ingen varenavne på INFO.

Accept: `docker build` lykkes. Containeren svarer på `/healthz`. En MCP-klient med token kan
liste tools over `/mcp`, og uden token får den 401. Testen bruger `httpx`/ASGI-transport og
MCP-klienten fra SDK'et.

## Bølge 2 (parallelt, efter bølge 1 er merget)

### Leveret i bølge 1: det, WP3 og WP4 bygger på

- `services.tx.transaction(conn, *, dry_run=False)`. Indlejrede kald bruger savepoints, så flere
  `consume_stock` kan køre i én ydre transaktion, og en ydre `dry_run` ruller det hele tilbage.
- Alle skrivende lagerservices tager `source` og `actor`. Brug `source="import"` (WP3) og
  `source="assumption"` (WP4).
- `add_stock(..., ref_source="handle:nemlig")`: præfikset til butiksreferencen er adskilt fra
  hændelsens `source`. Varer: `{name, quantity, unit?, location, best_before?, product_ref?,
  ean?, category?, label?, note?, source_ref?}`.
- `consume_stock` fejler ikke ved for lidt på lager. Svaret indeholder `consumed`, `shortfall`,
  `reserved_consumed` og ved underskud eller brug af reserveret lager en dansk `message`.
- `stock_view(...)["available"]` = quantity − reserved (planlagte retter).
- `matching.search_products(conn, query)` og `matching.match_tiers` til opslag uden oprettelse.
- HTTP: `app.py` har dependencyen `db_conn`, som holder databaselåsen. `/api/v1` ligger i `api.py`.

### WP3 · Import, baseline og indkøb

Ejer: `services/imports.py`, `services/baseline.py`, `tools/imports.py`,
`tests/test_imports.py`, `tests/test_baseline.py`, plus underkommandoen `import-baseline` i
`cli.py`.

- `import_items(source, external_ref, lines, location_overrides?, dry_run=True)`. Linje:
  `{name, quantity, product_ref?, ean?, unit?, category?, best_before?, skip?: bool}`. Svaret er
  pr. linje: matchet produkt (eller "nyt"), foreslået lokation og evt. kandidater ved
  tvetydighed. Ved `dry_run=False` lægges linjerne ind via `add_stock(source='import')`, og
  `imports` får en række med `raw_json`. Samme `(source, external_ref)` to gange giver en
  `PantryError`, der siger, at ordren allerede er importeret.
- Lokationsforslag: (1) hvor produktet sidst lå, (2) kategori-tabel (frost → Fryser, mejeri/kød/
  fisk/frugt og grønt → Køleskab, kolonial → første pantry-zone), (3) ellers første pantry-zone.
- `manage_baseline(action: add|update|remove, ...)` og `get_shopping_suggestions()`: baseline
  minus `available`-beholdning (pr. produkt eller kategori). Hvert forslag returnerer `{name,
  missing, unit, search_term, preferred_store, have, uncertain, other_units, baseline_id,
  category, unconfirmed}`. `unconfirmed` indeholder id, disponibel mængde, enhed og zone for
  ubekræftede poster i baselinens enhed; de indgår stadig i `have`.
- CSV-import: kolonner `name,min_quantity,unit,category,preferred_store,search_term,note`.

### WP4 · Opskrifter og madplan

Ejer: `services/recipes.py`, `services/meals.py`, `tools/meals.py`, `tests/test_recipes.py`,
`tests/test_meals.py`.

- `check_recipe(ingredients)`: ingrediens `{name, quantity?, unit?}`. Svar i tre lister: `have`,
  `partial` (med hvor meget der mangler) og `missing`. Enhedskonvertering kun inden for samme
  dimension (g/kg, ml/l/dl). Ellers sammenlignes antal, og usikkerheden markeres. Er den ene enhed
  vægt eller rumfang (400 g mod pakker), reserveres og trækkes højst én af lagerets enheder, og
  ingrediensen regnes som dækket.
- `consume_recipe(ingredients, dry_run=True)`: trækker fra via `consume_stock`. Basisvarer
  (salt, peber, olie, vand) springes over.
- `register_meal_plan(title, meals[{date, name, recipe_ref?, ingredients[]}])`: gemmer og
  reserverer (`meal_ingredients.stock_item_id`). Idempotent: findes en plan med samme titel og
  datoer, som har en ret, der ikke er sprunget over, gemmes intet, og svaret er den gemte plan med
  `already_registered=true` og en `message`. Skal planen erstattes, sættes dens retter først til
  `skipped`.
- `materialize_assumptions(conn)`: for retter med `date < today` og status `planned` oprettes
  `consumption_assumptions` (`pending`), og lageret trækkes fra med `source='assumption'`. Ubesvarede antagelser
  bliver `confirmed` `AUTO_CONFIRM_DAYS` efter, at spørgsmålet først blev vist (`asked_at`). Den er
  idempotent og kaldes i starten af alle
  madplan-tools og af `pantry://pending`.
- `get_pending_confirmations(limit=MAX_QUESTIONS)`: sorteret efter værdi og fordærvelighed
  (kort holdbarhed og fryser/køl først). Basisvarer udelades. Hvert element har et færdigt
  spørgsmål på dansk.
- `confirm_consumption(assumption_id | meal_id, actual_quantity? | remaining_quantity?,
  rejected?)`: et `meal_id` bekræfter alle antagelser for retten. Rettelser skriver en
  `adjusted`-hændelse.
- `mark_meal(meal_id, status)`: `skipped` frigiver reservationen og ruller evt. antagelser
  tilbage.

## Bølge 3

### WP5 · Resources, prompts og skill

Ejer: `tools/resources.py`, `plugin/**`, `tests/test_resources.py`.

- Resources `pantry://summary`, `pantry://expiring`, `pantry://pending`.
- Prompts `weekly_stocktake`, `plan_from_pantry`.
- Claude Code-plugin `plugin/` med skill `pantry-flow`: faste arbejdsgange på tværs af Pantry og
  (valgfrit) HandleMCP/BankMCP. Skillen tjekker, hvilke tools der findes, og springer resten
  over. Ingen tekst må antage, at HandleMCP eller BankMCP er installeret.

## Fase 3: Pantry-appen, OAuth 2.1, stregkode.

Navngivning: brugerfladen hedder "Pantry-appen" (en webapp på egen server, kan lægges på
hjemmeskærmen), ikke "dashboard". Sti `/app/`, env `PANTRY_APP_AUTH`, modul `webapp.py`.
Kildeværdien i `stock_events.source` og `meal_plans.source` er `'app'` (`Source.APP`). Den blev
rettet direkte i `001_init.sql` som en engangsundtagelse fra reglen om migrationer, fordi ingen
version var udgivet. Fra første udgivelse gælder reglen igen uden undtagelser.

Appens adgang følger API'et: bearer (statisk eller OAuth), ellers en cookie fra `/app/login`.
Cookien fra login-linket er en HMAC med nøglen i tabellen `app_secret` (migration 003). Fra 0.2
er login bygget om, se næste afsnit.

## 0.2 · Adgang uden .env og enheder (migration 004)

- **Hemmeligheder.** `auth.resolve` udfylder token og adgangskode fra `access_secrets`, hvor
  miljøet ikke har dem. Første start uden `PANTRY_TOKEN` og `PANTRY_OAUTH_PASSWORD` laver begge.
  Miljøet vinder altid, og en installation med værdier i miljøet gemmer intet. Tilstanden uden
  token, hvor serveren kun svarede på localhost, findes ikke længere: uden token kræves OAuth.
  `create_app` kører `resolve` og `check_settings` i én transaktion, så en afvist konfiguration
  ikke gemmer noget.
- **Opsætning.** `auth.Setup` holder engangskoden i hukommelsen og logges ved start.
  `/app/opsaetning` er åben, så længe den gemte adgangskode ikke er valgt (`setup_done_at IS
  NULL`), adgangskoden ikke kommer fra miljøet, og `PANTRY_APP_AUTH=token`. Derefter 404.
- **`auth.Gate`.** En hemmelighed med spærring pr. afsender. Adgangskoden har én Gate, som
  `/app/login` og OAuth's `/login` deler (`app.state.password`). Opsætningskoden har sin egen.
- **Enheder** (`devices.py`, `access_devices`). Én pr. browser, der logger ind. Cookien
  `pantry_app` er tilfældig, og kun dens SHA-256 gemmes. `webapp.require_access` sætter
  `domain.ACTOR` til enhedens navn, og `stock._log` bruger det, når kaldet ikke selv giver
  `actor`. Nye skrivninger gennem `_log` får dermed navnet uden ændringer.
- **Invitationer** (`access_invites`). Til én enhed, én gang, 15 minutter. GET på
  `/app/invitation/{kode}` viser kun siden; POST indløser. QR-koden er SVG fra `segno`.
- **Overgang.** Cookies fra login-linket `/app/login?token=…` virker stadig, og linket giver
  stadig en cookie, men står ikke længere i docs. Fjern det i en senere version.
- `revoke_all` sletter også enheder og invitationer. `access_*` udelades af `/api/v1/export`.
- Nye stier i appen bruger `url_for(...).path` i skabeloner og `request.url_for(...)` i Python,
  så de kan få et præfiks (Home Assistant ingress).
- **Regler fra sikkerhedsgennemgangen.** Token og adgangskode fra miljøet under 16 tegn afvises,
  når andre end maskinen kan nå serveren (M2). `PANTRY_APP_AUTH=none` svarer kun på localhost,
  værten fra `PANTRY_PUBLIC_URL` og `PANTRY_ALLOWED_HOSTS` (L1). Samtykkesiden fremhæver
  modtagerens vært og advarer, hvis den ikke er claude.ai eller claude.com, og `/register` har en
  grænse pr. afsender (L10). CSRF-tjekket udfylder standardporten (L14).

## 0.2 · Kom i gang (A11, A12, A13)

Ejer: `services/starter.py`, `data/starter_pack.json`, `migrations/006_focus.sql`, templates
`_focus.html`, `focus.html` og `starter.html`, blokken "Kom i gang" i `webapp.py`,
`tests/test_starter.py`, `plugin/skills/pantry-from-orders/` og `.claude-plugin/marketplace.json`.

- **Fokus (A11).** Tabellen `household_focus` (én række) gemmer, hvad husstanden holder styr på:
  `freezer`, `staples` eller `everything`. Uden række er intet valgt, og appen viser alle zoner som
  før. `starter.FOCUS_ZONES` er den eneste tabel, der afgør både startpakkens sektioner og de
  zoner, oversigten viser først. Introduktionens sidste trin stiller spørgsmålet, og knappen sender
  valget til `POST /app/fokus`. Valget kan ændres på `/app/fokus`.
- **Startpakke (A12).** Varerne ligger i `data/starter_pack.json`: en grundliste for fryser,
  køleskab og skab, husholdningsvarer til `everything` og små tillæg (`variant`) for børnefamilie
  og vegetar. Mængden tæller pakker som HandleMCP-importen. Intet navn må have alle sine ord som
  hele ord i et andet navn, ellers slår matchingen dem sammen. `tests/test_starter.py` tjekker det.
  API: `get_focus`, `set_focus`, `focus_zones(None)` giver alle zonetyper, `offer(conn)` giver
  sektioner og tilvalg med `on_stock` pr. vare, og `apply(conn, names, *, source, actor=None,
  dry_run=False)` giver status pr. vare og `counts` (`added`, `on_stock`, `ambiguous`,
  `baseline_added`). `apply` er idempotent: hvert navn går gennem `resolve_product(create=True)`,
  et eksisterende produkt beholder sin `default_unit`, og en aktiv lagervare eller en baseline
  røres ikke. Ruter: `GET/POST /app/startpakke`. Oversigten har en række under Gøremål, og et tomt
  lager viser et kort med vej dertil. De nye links er relative (`href="startpakke"`), så de virker
  under et stipræfiks.
- **Plugin (A13, L11).** Repoets rod er marketplacen `pantry-mcp` (`.claude-plugin/marketplace.json`)
  med pluginet `pantry` fra `./plugin`. Skillen `pantry-from-orders` fylder lageret fra de seneste
  HandleMCP-ordrer med `import_items` og `dry_run` og importerer kun det, brugeren bekræfter.
  `tests/test_resources.py` tjekker alle skills' backtick-navne mod Pantrys tools og
  marketplace-postens navn og sti.

## (Historisk overskrift) Planlægges, når fase 2 er merget.

## Til sidst: projektsite på pantrymcp.dk

Et site, der præsenterer projektet, med samme grundighed og pædagogik som handlemcp.dk:
hvad det er, hvordan det installeres, hvordan det virker alene og sammen med andre MCP'er.

Visuelt udtryk: Pantry er stedet, hvor vi opbevarer mad og varer, en livsnerve i hjemmet.
Jordnært, afdæmpede farver og eget udtryk. Ingen generisk AI-æstetik. Udtrykket findes
gennem en brainstorm- og prototypeproces med flere retninger side om side, før noget bygges.
Starter først, når produktet virker (efter fase 2–3).

## Den fælles indkøbsliste

Migration 005 gemmer frie linjer, krydser og behandlede ændringsnøgler. Forslag beregnes stadig
fra baseline. En klient sender en unik nøgle pr. ændring og den viste lagerhændelse ved kryds på
et baselineforslag. En senere genopfyldning ophæver krydset. `get_shopping_suggestions` beholder
`suggestions` og tilføjer `free_lines` og afkrydsninger. `add_to_shopping_list` tilføjer fritekst
og understøtter `dry_run`. Lagerets interne `add_stock` kan vælge et eksisterende produkt med
`product_id`, når navnet ikke er entydigt.

`/app/indkoeb` viser listen. `/liste`, `/aendringer` og `/paa-lager` under den sti bruges af
appen med almindelig Pantry-adgang og CSRF-tjek på skrivninger. Service workeren gemmer kun
offentlige skabeloner og statiske filer. Den senest viste liste og offlinekøen ligger i
browserens lokale lager. Der synkroniseres ved synlig side, ved genforbindelse og hvert 20.
sekund på indkøbssiden.

## Home Assistant

Ingress-tilstanden accepterer brugerfladen fra Supervisor og lader Home Assistant håndtere
login. Den bruger proxyens præfiks til links, formularer, statiske filer og redirects. REST, MCP,
Pantrys egne enhedsindstillinger og den selvstændige webapps offlinecache er uden for ingress.

Home Assistant-appen ligger i det separate repository `inumineq/pantry-mcp-homeassistant`.
Efter en stabil udgivelse kan release-workflowet opdatere appens version og basisimage via
`PANTRY_HA_RELEASE_TOKEN`, en GitHub-token med Actions-skriveadgang til det repository.
Workflowet `Opdatér Pantry-version` kan også startes manuelt dér efter en udgivelse.
