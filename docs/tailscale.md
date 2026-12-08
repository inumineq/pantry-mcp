# Pantry på dit tailnet med Tailscale

[Tailscale](https://tailscale.com) giver dine egne enheder adgang til Pantry over HTTPS uden
åbne porte i routeren. Serveren kan kun nås fra enheder på dit tailnet. Det er én af flere
valgfrie veje ([self-hosting.md](self-hosting.md) viser dem alle).

Vælg denne vej, hvis telefoner og computere i husstanden skal dele lageret privat. Tailscale
afgrænser netværksadgangen til tailnettet; personer med adgang kan stadig se og ændre lageret via
Pantry-appen. claude.ai kræver en separat offentlig HTTPS-adresse og er ikke en del af denne
private vej.

Der er to varianter:

- **Sidecar** (`deploy/compose.tailscale.yaml`): Tailscale kører i sin egen container ved siden af
  Pantry. Værten behøver ikke Tailscale.
- **Tailscale på værten** med `tailscale serve` foran `deploy/compose.yaml`. Se
  [Alternativ uden sidecar](#alternativ-uden-sidecar).

## Sidecar trin for trin

### 1. Forbered tailnettet

I Tailscales admin-konsol:

1. **DNS-siden:** slå MagicDNS og HTTPS-certifikater til. Her står også dit tailnets navn,
   `<dit-tailnet>.ts.net`.
2. **Access controls (policyen):** tilføj et tag, som Pantry-maskinen skal have:

   ```json
   "tagOwners": {
     "tag:pantry": ["autogroup:admin"]
   }
   ```

3. **Settings → Keys:** lav en auth-nøgle, og vælg tagget `tag:pantry`. En engangsnøgle er nok:
   maskinens identitet gemmes i volumet `tailscale-state`, så nøglen kun bruges første gang.
   Maskiner med tag udløber ikke efter den normale nøglelevetid.

### 2. Hent filerne og udfyld `.env`

```bash
mkdir pantry && cd pantry
base=https://raw.githubusercontent.com/inumineq/pantry-mcp/master/deploy
curl -fsSLO $base/compose.tailscale.yaml
curl -fsSLO $base/serve.json
curl -fsSL  $base/.env.example -o .env
```

Sæt i `.env`:

```bash
TS_AUTHKEY=tskey-auth-…         # nøglen fra trin 1
TS_HOSTNAME=pantry              # maskinens navn på tailnettet
```

Resten kan stå tomt. Pantry laver selv sit token og sin adgangskode ved første start.

### 3. Start

```bash
docker compose -f compose.tailscale.yaml up -d
docker compose -f compose.tailscale.yaml logs tailscale
```

Maskinen dukker op på admin-konsollens Machines-side med tagget `tag:pantry`. Adressen er
`https://<TS_HOSTNAME>.<dit-tailnet>.ts.net`. Er navnet optaget, giver Tailscale maskinen et
andet navn (fx `pantry-1`); det rigtige navn står på Machines-siden.

Tjek fra en anden enhed på tailnettet:

```bash
curl https://pantry.<dit-tailnet>.ts.net/healthz      # {"status":"ok","schema_version":...}
```

Det første kald kan tage nogle sekunder, mens certifikatet udstedes.

### 4. Sæt Pantry op

Find engangskoden i loggen:

```bash
docker compose -f compose.tailscale.yaml logs pantry | grep engangskoden
```

Åbn `https://pantry.<dit-tailnet>.ts.net/app/opsaetning` fra en enhed på tailnettet, skriv koden,
og vælg adgangskoden. Se [Første gang i app.md](app.md#første-gang).

## HTTPS med `serve.json`

`serve.json` får Tailscale i sidecaren til at lytte på port 443 med et gyldigt certifikat til
maskinens MagicDNS-navn og sende trafikken videre til Pantry på `127.0.0.1:8000`.
`${TS_CERT_DOMAIN}` udfyldes af containeren. `"AllowFunnel": false` betyder, at serveren ikke
kan nås fra internettet.

Pantry selv lytter kun på `127.0.0.1` inde i det delte netværk (`PANTRY_HOST: 127.0.0.1` i
compose-filen), så eneste vej ind er gennem Tailscale. Der udgives ingen porte på værten.

**Hvorfor HTTPS betyder noget for stregkoder:** browsere giver kun en side adgang til kameraet i
en sikker kontekst, dvs. over HTTPS eller fra `localhost`. Åbner du appen på
`http://<ip>:8000`, kan stregkodescanneren ikke starte og skriver "Kameraet kræver HTTPS". Brug altid `https://pantry.<dit-tailnet>.ts.net`.

## Hvem kan nå Pantry (policy)

Standardpolicyen i et nyt tailnet tillader al trafik mellem alle enheder. Vil du begrænse, hvem
der kan nå Pantry, så erstat standardreglen. Eksempel, hvor kun dine egne enheder og de
personer, du har delt maskinen med, kan nå Pantry, og kun på HTTPS:

```json
{
  "tagOwners": {
    "tag:pantry": ["autogroup:admin"]
  },
  "grants": [
    // Dine egne enheder. Skriv din login-adresse i Tailscale.
    {"src": ["you@example.com"], "dst": ["tag:pantry"], "ip": ["443"]},
    // Personer, du har delt maskinen med.
    {"src": ["autogroup:shared"], "dst": ["tag:pantry"], "ip": ["443"]}
  ]
}
```

Fjerner du standardreglen, gælder kun de regler, du selv skriver. Tilføj derfor også regler for
dine øvrige enheder, hvis de skal kunne nå hinanden. En maskine med tag har ingen adgang til
andre enheder, medmindre en regel giver den det, så Pantry-containeren kan ikke nå resten af dit
tailnet.

### Andre i husstanden

To måder, vælg den der passer:

- **Del maskinen.** På Machines-siden: vælg Pantry-maskinen og del den. Modtageren accepterer
  invitationen med sin egen Tailscale-konto og ser kun denne ene maskine. Reglen med
  `autogroup:shared` ovenfor giver adgang.
- **Inviter som bruger på dit tailnet.** På Users-siden: inviter personen. Personen bliver medlem
  og kan se de enheder, policyen tillader. Tilføj personens adresse i reglens `src`, eller brug
  `autogroup:member` for alle medlemmer.

Begge skal installere Tailscale-appen på telefonen og logge ind.

## Pantry-appen på telefonen

1. Installer Tailscale-appen, og log ind på samme tailnet (eller acceptér delingen).
2. På en enhed, der er logget ind i Pantry-appen: vælg **Telefoner og enheder**, skriv telefonens
   navn, og tryk **Lav QR-kode**.
3. Scan koden med telefonens kamera, og tryk **Log ind**. På iPhone skal invitationen åbne i Safari.
   Invitationen virker én gang og i et kvarter.
4. **Føj til hjemmeskærm**, når telefonen er logget ind:
   - iPhone (Safari): Del → Føj til hjemmeskærm.
   - Android (Chrome): menuen → Føj til startskærm (eller Installer app).

   Appen åbner derefter uden adresselinje og er logget ind.

Detaljer om adgang, `PANTRY_APP_AUTH=none` og kiosk-mode står i [app.md](app.md).

## Claude Desktop og Claude Code via tailnettet

Computeren skal køre Tailscale og være på tailnettet. Begge klienter sender Pantrys token som
bearer-token. Serveren behøver ikke OAuth eller Funnel. Tokenet er `PANTRY_TOKEN`, eller det,
Pantry selv har lavet:

```bash
docker compose -f compose.tailscale.yaml exec pantry pantry-mcp token
```

**Claude Code:**

```bash
claude mcp add --scope user --transport http pantry https://pantry.<dit-tailnet>.ts.net/mcp \
  --header "Authorization: Bearer <token>"
```

**Claude Desktop** kan ikke selv sende en header til en remote server. Broen
[mcp-remote](https://www.npmjs.com/package/mcp-remote) (kræver Node.js) kører lokalt og gør det.
Åbn Settings → Developer → Edit Config, og tilføj:

```json
{
  "mcpServers": {
    "pantry": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://pantry.<dit-tailnet>.ts.net/mcp",
               "--header", "Authorization: Bearer <token>"]
    }
  }
}
```

Genstart Claude Desktop bagefter.

## Funnel (valgfrit)

Funnel gør serveren offentlig på internettet. Brug det kun, hvis du vælger claude.ai eller
Claude-mobilappen; almindelig Pantry-adgang på tailnettet kræver det ikke. Offentlig brug kræver
OAuth. Tillad Funnel for maskinen i policyen:

```json
"nodeAttrs": [
  {"target": ["tag:pantry"], "attr": ["funnel"]}
]
```

Resten (`serve.funnel.json`, `PANTRY_PUBLIC_URL`, `PANTRY_OAUTH_PASSWORD`) og afvejningen står i
[claude-ai.md](claude-ai.md).

## Alternativ uden sidecar

Har værten allerede Tailscale, kan du bruge den almindelige `compose.yaml` og lade værtens
Tailscale stå for HTTPS.

1. Installer Tailscale på værten, og log ind. Vil du bruge tagget fra policyen:

   ```bash
   sudo tailscale up --advertise-tags=tag:pantry
   ```

2. Start Pantry med `compose.yaml` som i
   [self-hosting.md, afsnit B](self-hosting.md#b-docker-compose-på-en-hjemmeserver). Behold
   `PANTRY_BIND=127.0.0.1`.
3. Sæt Tailscale Serve foran porten:

   ```bash
   sudo tailscale serve --bg 8000
   tailscale serve status
   ```

Adressen bliver `https://<værtens-navn>.<dit-tailnet>.ts.net`. Fjern det igen med
`sudo tailscale serve reset`.

Forskelle fra sidecaren: hele værten er på tailnettet, ikke kun Pantry. Brug policyen til at
begrænse adgangen. `PANTRY_APP_AUTH=none` virker ikke her, fordi Pantry i containeren
lytter på alle adresser; serveren nægter at starte med den indstilling.

## Fejlfinding

**Maskinen dukker ikke op i admin-konsollen.** Se `docker compose -f compose.tailscale.yaml logs
tailscale`. Typiske årsager: auth-nøglen er udløbet eller allerede brugt, eller tagget
`tag:pantry` mangler i `tagOwners`.

**Navnet kan ikke slås op.** Er MagicDNS slået til, og er enheden forbundet til Tailscale? Tjek
maskinens rigtige navn på Machines-siden.

**Certifikatfejl eller ingen HTTPS.** HTTPS-certifikater skal være slået til på DNS-siden. Vent
lidt efter første kald.

**Forbindelsen hænger eller afvises.** Tillader policyen din enhed at nå `tag:pantry` på port 443?
Admin-konsollen kan teste policyen for en bestemt bruger og maskine.

**`/healthz` svarer, men Claude får 401.** Bearer-tokenet mangler eller er forkert. Det skal være
præcis det, `pantry-mcp token` viser.

**Appen siger "Log ind".** Log ind med adgangskoden, eller bed om en invitation fra en enhed, der er
logget ind. Se [app.md](app.md#tilføj-en-telefon).

**Scanneren starter ikke.** Brug `https://`-adressen, og giv browseren lov til kameraet.

**Pantry-containeren genstarter hele tiden.** Se `docker compose -f compose.tailscale.yaml logs
pantry`. Serveren skriver, hvilken indstilling den ikke vil starte med.
