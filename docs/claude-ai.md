# Pantry i claude.ai (web og mobil)

Denne vejledning forbinder din egen Pantry-server til claude.ai som custom connector. Det er én
af flere valgfrie veje. Pantry virker lige så godt over stdio eller på dit tailnet med Claude
Code og Claude Desktop ([self-hosting.md](self-hosting.md), [tailscale.md](tailscale.md)).

Vælg claude.ai, hvis du vil bruge connectoren på web eller i Claude-mobilappen. Det kræver en
offentligt tilgængelig HTTPS-adresse og OAuth. Login beskytter adgangen, men serverens login- og
connector-endpoints er synlige fra internettet, og samtalens Pantry-data går gennem Anthropics
servere. Funnel er valgfrit: brug det, eller en egen HTTPS-proxy.

## Forudsætninger

claude.ai forbinder fra Anthropics servere, ikke fra din telefon eller computer. Derfor skal:

1. **serveren kunne nås fra internettet over HTTPS.** En adresse, der kun findes på dit tailnet
   eller dit lokalnet, virker ikke.
2. **OAuth være slået til.** Det sker, når `PANTRY_PUBLIC_URL` er sat:

   | Variabel | Eksempel | Betydning |
   | --- | --- | --- |
   | `PANTRY_PUBLIC_URL` | `https://pantry.example.com` | Den offentlige adresse. Kun `https://` og host, ingen sti. |
   | `PANTRY_OAUTH_PASSWORD` | tom | Adgangskoden på login-siden. Tom: du vælger den på opsætningssiden ved første start ([app.md](app.md#første-gang)). Sætter du den selv, skal den have mindst 16 tegn. |

   Har du selv sat `PANTRY_TOKEN`, skal du også sætte `PANTRY_OAUTH_PASSWORD`, ellers nægter
   serveren at starte. Tokenet virker stadig som bearer ved siden af OAuth.

## Gør serveren offentlig

Vælg én af to måder.

**A. Tailscale Funnel.** Ingen åbne porte i routeren og intet eget domæne. Kør først
sidecar-varianten fra [tailscale.md](tailscale.md). Tillad derefter Funnel for maskinen i
tailnettets policy (se [Funnel i tailscale.md](tailscale.md#funnel-valgfrit)), og sæt i `.env`:

```bash
TS_SERVE_FILE=serve.funnel.json
PANTRY_PUBLIC_URL=https://pantry.<dit-tailnet>.ts.net
```

`PANTRY_APP_AUTH` skal være `token` (standard). Med `none` nægter serveren at starte, fordi appen
ellers ville være åben for hele internettet. Du logger ind i appen med samme adgangskode som i
claude.ai.

Hent `serve.funnel.json` til samme mappe som compose-filen, og genstart:

```bash
curl -fsSLO https://raw.githubusercontent.com/inumineq/pantry-mcp/master/deploy/serve.funnel.json
docker compose -f compose.tailscale.yaml up -d
```

**B. Egen reverse proxy.** Du har et domæne, og en proxy (Caddy, nginx o.l.) terminerer HTTPS
og sender videre til Pantry. Opsætningen står i
[self-hosting.md, afsnit D](self-hosting.md#d-bag-egen-reverse-proxy-med-https). Sæt i `.env`:

```bash
PANTRY_PUBLIC_URL=https://pantry.example.com
```

og genstart med `docker compose up -d`.

Er Pantry ikke sat op endnu, så gør det nu: find engangskoden med `docker compose logs pantry`, og
åbn `<PANTRY_PUBLIC_URL>/app/opsaetning`. Når adgangskoden er valgt, viser siden adressen til
connectoren.

Tjek fra en maskine uden for dit netværk (fx telefonen på mobildata uden Tailscale):

```bash
curl https://pantry.example.com/healthz
curl https://pantry.example.com/.well-known/oauth-authorization-server
```

Det første giver `{"status":"ok",...}`. Det andet giver JSON, hvor `issuer` er din
`PANTRY_PUBLIC_URL`. Får du `{"error": "unauthorized"}`, er OAuth ikke slået til.

## Tilføj connectoren i claude.ai

Menuerne i claude.ai ændrer sig af og til. Navnene her er de nuværende.

1. Åbn claude.ai i en browser, og gå til indstillingerne. Find **Connectors**.
2. Vælg at tilføje en **custom connector**. Giv den et navn, fx `Pantry`, og skriv URL'en:

   ```text
   https://pantry.example.com/mcp
   ```

   Altså `<PANTRY_PUBLIC_URL>/mcp`, præcis med samme host som `PANTRY_PUBLIC_URL`. Felterne
   til OAuth client ID og secret (under avancerede indstillinger) skal være tomme: Claude
   registrerer sig selv hos Pantry.
3. Vælg **Connect**. claude.ai åbner Pantrys login-side, "Giv adgang til Pantry". Den viser med
   fed skrift, hvem der får adgang, fx **claude.ai**. Står der **Ukendt modtager**, er det ikke
   Claude, der beder om adgang. Så luk siden uden at logge ind.
4. Skriv adgangskoden, og tryk **Log ind**. Du sendes tilbage til claude.ai, og connectoren står
   som forbundet.

Hvad der sker ved login: Pantry giver Claude et adgangstoken, der gælder en time, og et
refresh-token, der gælder 30 dage. Claude fornyr dem automatisk, så du forbliver logget ind,
så længe connectoren bruges mindst hver 30. dag. Pantry gemmer kun hashes af tokens, aldrig
adgangskoden i klartekst.

Hvem kan tilføje connectors, og hvor mange, afhænger af dit abonnement. I organisationer er det
ofte en administrator, der tilføjer dem. Se Anthropics egen hjælp, hvis du ikke kan finde
punktet.

## Brug den i en samtale

Start en ny samtale. Åbn menuen med værktøjer og connectors ved skrivefeltet, og slå Pantry til.
Spørg fx: "Hvad har vi i fryseren?"

**Mobilappen:** Connectors, du har tilføjet på claude.ai, findes også i Claude-appen på telefonen,
når du er logget ind med samme konto. Slå Pantry til i samtalens værktøjsmenu på samme måde.
Telefonen behøver ikke Tailscale til dette, fordi forbindelsen går via Anthropics servere.

## Alternativer: Claude Desktop og Claude Code

Du behøver ikke claude.ai eller en offentlig server for at bruge Pantry med Claude.

| Klient | Lokalt | Remote med bearer-token |
| --- | --- | --- |
| Claude Code | `claude mcp add --scope user pantry -- uvx pantry-mcp` | `claude mcp add --scope user --transport http pantry <url>/mcp --header "Authorization: Bearer <token>"` |
| Claude Desktop | `uvx pantry-mcp` i konfigurationen | Broen `mcp-remote` med `--header` |

Konfigurationen til Claude Desktop står i [self-hosting.md, afsnit A](self-hosting.md#a-lokalt-over-stdio)
(lokalt) og i [tailscale.md](tailscale.md#claude-desktop-og-claude-code-via-tailnettet) (remote).
Remote-varianterne virker med en adresse på dit tailnet, så serveren ikke behøver at være
offentlig.

Connectors i Claude Desktop, der er tilføjet via claude.ai, bruger samme OAuth-forbindelse som
ovenfor og kræver altså også en offentlig server.

## Afvejningen om privatliv

- **Serveren er offentlig.** Login-siden og `/mcp` kan nås af alle, der kender adressen.
  Adgangskoden og de udstedte tokens er det eneste, der beskytter dit lager. Efter 10 forkerte
  adgangskoder inden for et kvarter afviser Pantry alle login-forsøg i et kvarter.
- **Lagerets indhold passerer Anthropic.** Svarene fra Pantry går gennem Anthropics servere,
  når du bruger claude.ai. Det gør de også, når Claude Code eller Claude Desktop læser dem, for
  modellen kører hos Anthropic. Forskellen er, at selve serveren ikke er offentlig på de andre
  veje.
- **Tokenet virker også udefra.** Bearer-tokenet giver fuld adgang til `/mcp` og `/api/v1`. Det
  token, Pantry selv laver, er langt og tilfældigt. Sætter du `PANTRY_TOKEN` selv, nægter en
  offentlig server at starte med et token under 16 tegn.
- **Adgangskoden åbner også appen.** Du logger ind i Pantry-appen på `/app/login` med samme
  adgangskode ([app.md](app.md#adgangskoden)). Spærringen efter forkerte forsøg gælder samlet for
  appen og claude.ai.

Vil du ikke have en offentlig server, så brug stdio eller dit tailnet og spring claude.ai over.

## Fejlfinding

Se serverens log:

```bash
docker compose logs pantry       # tilføj -f compose.tailscale.yaml i Tailscale-varianten
```

**Serveren starter ikke.** Loggen siger hvorfor. Typisk: kun én af `PANTRY_PUBLIC_URL` og
`PANTRY_OAUTH_PASSWORD` er sat, adressen bruger `http://`, eller den har en sti (`/mcp` hører
ikke med i `PANTRY_PUBLIC_URL`).

**401 på `/mcp`.** Det er forventet uden login. Tjek headeren:

```bash
curl -si -X POST https://pantry.example.com/mcp | grep -i www-authenticate
```

- `Bearer resource_metadata="https://pantry.example.com/.well-known/oauth-protected-resource/mcp"`:
  OAuth er slået til, og claude.ai kan finde login-siden.
- Kun `Bearer`: OAuth er ikke slået til. Tjek, at `PANTRY_PUBLIC_URL` står i `.env`, og at
  containeren er genstartet.

Får claude.ai 401, efter at connectoren har virket, er tokens ryddet eller udløbet. Forbind
connectoren igen fra indstillingerne.

**Login afvist.**

- "Forkert adgangskode.": adgangskoden er forkert. Pantry læser `PANTRY_OAUTH_PASSWORD` ved
  start, så efter en ændring skal containeren genstartes. Har du glemt den, du valgte ved
  opsætningen, så sæt `PANTRY_OAUTH_PASSWORD`. Den vinder.
- "For mange forkerte forsøg. Vent et kvarter.": spærringen fra privatlivsafsnittet. Vent, eller
  genstart serveren (spærringen ligger kun i hukommelsen).
- "Login-anmodningen er udløbet": login-siden har været åben i mere end 10 minutter, eller den er
  allerede brugt. Start forbindelsen forfra fra claude.ai.

**Connectoren vil ikke forbinde.**

1. Kan adressen nås udefra? Kør `curl https://pantry.example.com/healthz` fra et andet netværk.
   Med Funnel: står `TS_SERVE_FILE=serve.funnel.json` i `.env`, og tillader policyen Funnel?
2. Svarer `/.well-known/oauth-authorization-server` med JSON, og er `issuer` præcis
   `PANTRY_PUBLIC_URL`?
3. Er connector-URL'en `<PANTRY_PUBLIC_URL>/mcp`, med samme host? Pantry afviser login til en
   anden adresse end sin egen `/mcp`.
4. Bag egen proxy: er buffering slået fra (nginx `proxy_buffering off`)? MCP bruger streams.
5. Svarer `/register` med 429 og "For mange registreringer"? Pantry tager højst 10 nye
   registreringer i timen pr. afsender. Vent en time, og forbind igen.

## Tilbagekald adgang

OAuth-logins har ingen navne i Pantry. Tilbagekaldelse gælder derfor alle forbindelser, der er
logget ind med OAuth. Telefoner og browsere i Pantry-appen kan logges ud én ad gangen
([app.md](app.md#enheder)).

**Fjern connectoren i claude.ai.** Det stopper Claude i at bruge den. Pantry har standard-
endpointet `/revoke` (RFC 7009), som en klient kan kalde for at ugyldiggøre sine tokens. Om
claude.ai kalder det, når du fjerner connectoren, styres af claude.ai. Vil du være sikker, så
log også alle ud som nedenfor.

**Log alle ud.** Virker med det samme, også mens serveren kører:

```bash
docker compose exec pantry pantry-mcp revoke-all
```

(Tilføj `-f compose.tailscale.yaml` efter `docker compose` i Tailscale-varianten. Uden Docker:
`pantry-mcp revoke-all` med samme `PANTRY_DB` som serveren.)

Kommandoen sletter alle OAuth-tokens og ubrugte login-koder og alle enheder og invitationer i
Pantry-appen, så også appen er logget ud overalt ([app.md](app.md#log-alle-ud)). Den skriver, hvad
den slettede, fx:

```text
Slettet: 1 OAuth-logins (1 adgangstokens, 1 refresh-tokens) og 0 ubrugte login-koder.
Slettet: 3 enheder og 0 ubrugte invitationer. Appens cookie-nøgle er skiftet.
Alle er logget ud af appen. Tokenet og adgangskoden virker stadig. Skift dem, hvis de er sluppet ud.
```

Bagefter skal connectoren i claude.ai forbindes igen.

**Skift adgangskoden.** Sæt en ny `PANTRY_OAUTH_PASSWORD`, og genstart. Den vinder over den, du
valgte ved opsætningen. Det forhindrer nye
logins med den gamle adgangskode, men allerede udstedte tokens og app-cookies virker videre. Kør
derfor også `pantry-mcp revoke-all`.

**Slå OAuth fra.** Tøm `PANTRY_PUBLIC_URL`, og genstart. Så afvises
alle OAuth-tokens, og login-siden findes ikke længere. Med Funnel: sæt også
`TS_SERVE_FILE=serve.json`, så serveren ikke længere er offentlig.

**Skift `PANTRY_TOKEN`**, hvis du tror, bearer-tokenet er sluppet ud. Har Pantry selv lavet
tokenet, så sæt `PANTRY_TOKEN` til et nyt. Det vinder over det gemte. Det logger også telefoner
ud, der loggede ind med login-linket før version 0.2.
