# Pantry-appen

Pantry-appen er en webapp, som din egen Pantry-server leverer. Den åbner i telefonens browser og
kan lægges på hjemmeskærmen som en app. Du skal ikke bruge App Store eller Google Play. Med appen
registrerer, scanner og tæller du varer uden at åbne jeres AI-assistent. Appen og assistenten læser
og skriver de samme data.

Adressen er `/app/` på din server, fx `https://pantry.<dit-tailnet>.ts.net/app/`. `/` sender
videre til `/app/`.

Vælg adgangsvej efter, hvem der skal nå serveren: lokalt for én computer, Tailscale for telefoner
og andre enheder på husstandens tailnet, eller offentlig HTTPS hvis claude.ai skal forbinde.
Tailnettet begrænser, hvem der kan nå serveren; med offentlig HTTPS er serveren synlig fra
internettet og skal beskyttes med login. Funnel er kun én valgfri HTTPS-mulighed. Se
[self-hosting.md](self-hosting.md) for valg og opsætning.

## Hvad appen kan

Menuen nederst har fem punkter: Lager, Indkøb, Tilføj, Bekræft og Optæl.

| Side | Indhold |
| --- | --- |
| Lager | Varer, der snart skal bruges, antal varer pr. zone og genveje til Pak en levering ud, startpakken, historikken, telefoner og enheder og introduktionen. De zoner, I holder styr på, står først. |
| Zone | Varerne i en zone, grupperet efter kategori, med farve for holdbarhed. Hver vare har knapperne Brugt og Halvt. Knappen med de tre prikker åbner et ark, hvor du også kan flytte varen til en anden zone eller kassere den med årsag. |
| Tilføj | Ny vare med mængde, enhed, zone, holdbarhed og kategori. Navnefeltet foreslår kendte varer. Scanner stregkoder. |
| Pak en levering ud | Flere varer i træk. Scan eller skriv en vare, tjek mængde og zone, og tryk Næste vare. Til sidst viser appen, hvad der blev lagt i hver zone. |
| Indkøb | Varer under baseline og det, I selv skriver på listen. Krydser og linjer deles med hele husstanden. Listen kan kopieres. |
| Bekræft | Madplanens åbne spørgsmål: blev retten lavet, og hvor meget blev der brugt? Her vises den planlagte mængde, hvor meget Pantry allerede har trukket fra lageret som en antagelse, og at dit svar registrerer det faktiske forbrug og retter lageret til. Ubesvarede antagelser bekræftes automatisk syv dage efter, at spørgsmålet først blev vist. |
| Optæl | Gå en zone igennem vare for vare: stadig der, væk eller ny mængde. |
| Startpakke | Almindelige basisvarer til de zoner, I holder styr på, med tillæg for børnefamilie og vegetar. Sæt flueben ved det, I har, og tryk Læg på lager. Varerne kommer på lager og på baselinen. Det, der allerede er på lager, er krydset af og lægges ikke på igen. |
| Historik | De seneste 100 hændelser med kilde (assistenten, appen, import, madplan) og kasserede varer pr. måned. |

Alt, du gør i appen, står i historikken med appen som kilde og enhedens navn.

### Fortryd

Når du trykker Brugt, Halvt, flytter eller kasserer en vare, viser appen ændringen med det samme
og en besked med knappen **Fortryd** i otte sekunder. Først derefter sendes ændringen til serveren.
Skifter du side eller lukker appen inden da, sendes den med det samme. Trykker du Fortryd, er der
intet sket, og historikken får ingen linje.

I en zone kan du også stryge en vare mod venstre for at markere den som brugt.

Uden JavaScript virker knapperne stadig, men uden fortrydelse.

### Introduktion

Første gang appen åbnes på en enhed, viser den fem korte sider: hvad Pantry er, hvordan zonerne
virker, hvordan appen lægges på hjemmeskærmen, at scanneren bruger kameraet, og hvad I vil holde
styr på. **Spring over** står øverst på alle fem. Appen husker på enheden, at introduktionen er set.
Du finder den igen under **Sådan bruger du appen** på siden Lager eller på `/app/velkommen`.

Den sidste side har tre valg: kun fryseren, fryser og faste varer eller det hele. **Kom i gang**
gemmer valget for hele husstanden og åbner startpakken. Valget afgør, hvilke varer startpakken
viser, og hvilke zoner der står først på Lager. I kan skifte på `/app/fokus` eller via **Skift** i
startpakken.

## Adgang

`PANTRY_APP_AUTH` bestemmer, hvordan appen beskyttes.

### `token` (standard)

Appen kræver login. Hver telefon og browser, der logger ind, er en enhed med sit eget navn, fx
"Annes iPhone". Navnet står i historikken ved det, enheden gør. Appen accepterer:

- en enheds cookie, som browseren får ved opsætningen, ved login med adgangskoden eller fra en
  invitation. Cookien gælder i 400 dage,
- headeren `Authorization: Bearer <token>` med Pantrys token,
- et OAuth-adgangstoken som bearer, når OAuth er slået til ([claude-ai.md](claude-ai.md)).

#### Første gang

Starter Pantry uden `PANTRY_TOKEN` og `PANTRY_OAUTH_PASSWORD`, laver serveren selv et langt token og
en adgangskode og gemmer dem i databasen. Du skal ikke redigere `.env`. Indtil du har valgt
adgangskoden, beder appen om opsætning:

1. Find engangskoden i serverens log, fx med `docker compose logs pantry`:

   ```text
   Pantry er ikke sat op. Åbn /app/opsaetning på serverens adresse, fx http://localhost:8000/app/opsaetning, og skriv engangskoden HXRT-4MKP-Q9WD.
   ```

2. Åbn `/app/opsaetning` på serverens adresse, og skriv koden.
3. Vælg adgangskoden (mindst 16 tegn, fx fire tilfældige ord) og et navn til enheden. Browseren er
   nu logget ind.
4. Siden viser de næste trin: tilføj telefonerne, og forbind Claude. Er `PANTRY_PUBLIC_URL` sat, står
   adressen til connectoren der.

Når adgangskoden er valgt, er opsætningssiden lukket for altid. Uden koden kan ingen bruge den, og
koden står kun i loggen. Genstarter serveren før opsætningen, laver den en ny kode.

Værdier i miljøet vinder altid over dem, Pantry har lavet. Har du glemt adgangskoden, så sæt
`PANTRY_OAUTH_PASSWORD`, og genstart. `pantry-mcp token` viser tokenet, fx til Claude Code eller
scripts mod `/api/v1`.

#### Tilføj en telefon

1. Åbn appen på en enhed, der er logget ind, og vælg **Telefoner og enheder** på siden Lager.
2. Skriv telefonens navn, og tryk **Lav QR-kode**.
3. Scan koden med telefonens kamera. Du kan også sende linket under koden i en besked.
4. Telefonen åbner en side med knappen **Log ind**. Tryk på den. Telefonen er nu logget ind.

En invitation virker én gang og udløber efter et kvarter. Telefonen skal kunne nå serveren, fx med
Tailscale-appen på samme tailnet ([tailscale.md](tailscale.md#andre-i-husstanden)). Brug Safari på
iPhone, og læg først appen på hjemmeskærmen bagefter ([På hjemmeskærmen](#på-hjemmeskærmen)).

Er ingen enhed logget ind endnu, fx på en installation med kun `PANTRY_TOKEN`, så lav invitationen på
serveren:

```bash
pantry-mcp invite --name "Annes iPhone" --url https://pantry.<dit-tailnet>.ts.net
```

Kommandoen viser QR-koden i terminalen. Uden `--url` bruger den `PANTRY_PUBLIC_URL`. I Docker:
`docker compose exec pantry pantry-mcp invite …`.

#### Enheder

**Telefoner og enheder** viser alle enheder, der er logget ind, og hvornår de sidst blev brugt.
**Log ud** logger én enhed ud med det samme. De andre er stadig logget ind. Er en telefon blevet
væk, så log den ud her.

Telefoner, der loggede ind med login-linket før version 0.2, er stadig logget ind, men står ikke på
listen. De logges ud med `pantry-mcp revoke-all`. Brug invitationer til nye telefoner.

#### Adgangskoden

Adgangskoden er den, du valgte ved opsætningen, eller `PANTRY_OAUTH_PASSWORD`. På `/app/login`
skriver du den og et navn til enheden. Skriver du intet navn, gætter appen ud fra browseren, fx
"iPhone".

Formularen deler spærringen med OAuth-login, og spærringen gælder pr. afsender. Efter 10 forkerte
adgangskoder inden for et kvarter fra samme adresse afvises login fra den adresse i et kvarter, både
i appen og fra claude.ai. Andre kan stadig logge ind.

Bag en proxy på samme maskine (Tailscale Serve og Funnel i `compose.tailscale.yaml`, eller Caddy og
nginx foran `pantry-mcp serve`) er adressen den, proxyen skriver sidst i `X-Forwarded-For`. Sender
proxyen ikke den header, deler alle ét loft på 30 forkerte forsøg. Med `compose.yaml` kommer alle
forbindelser fra Dockers netværk og ikke fra samme maskine, så der deler alle loftet på 10.

### Log alle ud

```bash
pantry-mcp revoke-all
```

(I Docker: `docker compose exec pantry pantry-mcp revoke-all`. Tilføj `-f compose.tailscale.yaml`
efter `docker compose` i Tailscale-varianten.)

Kommandoen logger alle telefoner og browsere ud med det samme, også mens serveren kører. Den sletter
alle enheder, ubrugte invitationer, OAuth-tokens og ubrugte login-koder og skriver, hvor mange den
slettede. Tokenet og adgangskoden virker stadig. Bagefter logger hver enhed ind igen med
adgangskoden eller en invitation fra `pantry-mcp invite`.

### `none`

Ingen login. Alle, der kan nå serveren, kan bruge appen. `/mcp` og `/api/v1` kræver stadig
tokenet.

Serveren starter kun med `none`, når `PANTRY_HOST=127.0.0.1`, dvs. når Pantry kun kan nås gennem en
proxy på samme maskine, og `PANTRY_PUBLIC_URL` ikke er sat. I praksis betyder det sidecar-varianten
`compose.tailscale.yaml` med `serve.json`. Adgangen til dit tailnet er så adgangskontrollen.

Appen svarer kun på `localhost` og på de værter, du skriver i `PANTRY_ALLOWED_HOSTS`, fx
`PANTRY_ALLOWED_HOSTS=pantry.<dit-tailnet>.ts.net`. Ellers kunne en fremmed hjemmeside bruge appen
gennem din browser (DNS rebinding). Afviser appen med "Ukendt adresse", så tilføj adressen, og
genstart.

Brug ikke `none` sammen med Tailscale Funnel (`serve.funnel.json`), heller ikke uden
`PANTRY_PUBLIC_URL`: så er appen åben for hele internettet. Serveren kan ikke selv se, om Funnel er
slået til.

## På hjemmeskærmen

Log ind i telefonens browser først, hvis du bruger `token`. Åbn derefter appen, og:

- iPhone og iPad (Safari): tryk på Del, og vælg Føj til hjemmeskærm.
- Android (Chrome): åbn menuen, og vælg Føj til startskærm eller Installér app. Tilbyder Chrome
  selv at installere appen, viser introduktionen også knappen **Installér nu**.

Rækkefølgen betyder noget på iPhone. Siden iOS 17.2 kopierer Safari sine cookies til appen, når du
lægger den på hjemmeskærmen, så appen er logget ind fra start
([WebKit](https://webkit.org/blog/14787/webkit-features-in-safari-17-2/)). Lagde du appen på
hjemmeskærmen før login, så slet den, log ind i Safari, og læg den på igen.

Appen åbner derefter på `/app/` uden adresselinje, i lyst eller mørkt udseende efter telefonens
indstilling. Holder du fingeren på ikonet, er der på Android genveje til Tilføj vare, Pak en levering ud og Indkøb.

Appen virker kun, mens telefonen kan nå serveren. Den gemmer ikke lageret på telefonen.

## Kiosk-mode

Til en skærm eller tablet på væggen i køkkenet:

```text
https://pantry.<dit-tailnet>.ts.net/app/?kiosk=1
```

`?kiosk=1` skjuler menuen nederst og gør teksten større. På siden Lager genindlæses siden hvert
5. minut. Kiosk-visningen viser aldrig introduktionen. Parameteren gælder kun for den side, den står på: trykker du dig videre til en zone,
vises den almindelige visning. Med `token` skal enheden være logget ind først.

## Stregkodescanner

På siden Tilføj: tryk **Scan stregkode**, og hold stregkoden inden for rammen. I Pak en levering
ud åbner scanneren af sig selv ved hver vare. Scanneren læser EAN-13, EAN-8, UPC-A og UPC-E, også
når stregkoden står på højkant. Når koden er læst, bliver rammen grøn, og nummeret står i
billedet. Telefonen bipper, hvis lyden er slået til, og på Android vibrerer den også. iPhone kan
ikke vibrere fra en webapp. Derefter lukker scanneren.

Scanneren bruger browserens indbyggede stregkodelæser (`BarcodeDetector`), hvor den findes. Det
gør den i Chrome på Android. Ellers bruger den et medfølgende bibliotek (ZXing), fx i Safari på
iPhone. Vil du tvinge biblioteket, så tilføj `?scanner=zxing` til adressen, fx
`/app/tilfoej?scanner=zxing`. Det er nyttigt, hvis den indbyggede læser driller på en bestemt
telefon.

Kan kameraet det, viser scanneren knapperne **Lys** (lommelygte) og **2×** (zoom). På mange
telefoner findes de ikke, især på iPhone.

Under kamerabilledet kan du altid skrive nummeret under stregkoden i hånden (8, 12, 13 eller 14
cifre). Appen tjekker det sidste ciffer, kontrolcifferet, så en tastefejl bliver fanget, før
nummeret slås op.

En fundet stregkode slås op:

1. først i dine egne varer,
2. derefter i [Open Food Facts](https://world.openfoodfacts.org), medmindre `OFF_LOOKUP=false`.

Navn, kategori og en foreslået zone udfyldes. Er stregkoden ukendt, skriver du navnet selv. Næste
gang genkendes den. Kan serveren ikke nå Open Food Facts inden for 4 sekunder, skriver appen det i
stedet for at kalde stregkoden ukendt. Så skriver du også navnet selv.

Kameraet kræver HTTPS (eller `localhost`) og din tilladelse i browseren. Går det galt, skriver
scanneren hvorfor:

| Besked | Årsag og løsning |
| --- | --- |
| Kameraet kræver HTTPS | Appen er åbnet på en `http://`-adresse. Med Tailscale og `serve.json` har du HTTPS ([tailscale.md](tailscale.md#https-med-servejson)). |
| Kameraet er blokeret | Du har sagt nej til kameraet. Giv lov i browserens indstillinger for siden, og tryk Prøv igen. |
| Intet kamera fundet | Enheden har ikke et kamera, browseren kan bruge. |
| Kameraet er optaget | En anden app bruger kameraet. Luk den, og tryk Prøv igen. |
| Kameraet kunne ikke starte | Alt andet. Tryk Prøv igen, eller skriv nummeret. |

Kameraet slukkes, når scanneren lukkes, når du skifter side, og når appen går i baggrunden.
Billederne forlader ikke telefonen.

## Fejlfinding

- **"Log ind":** log ind med adgangskoden på `/app/login`, eller bed om en invitation fra en enhed, der
  er logget ind. Har nogen kørt `pantry-mcp revoke-all`, skal alle logge ind igen.
- **"Pantry er ikke sat op endnu":** opsætningen mangler. Se [Første gang](#første-gang).
- **"Invitationen virker ikke":** den er brugt eller mere end et kvarter gammel. Bed om en ny.
- **Appen på hjemmeskærmen beder om login, selvom Safari er logget ind:** appen blev lagt på
  hjemmeskærmen før login. Slet den, og læg den på igen fra Safari.
- **"For mange forkerte forsøg. Vent et kvarter.":** spærringen efter forkerte adgangskoder. Vent, eller
  genstart serveren.
- **"Afvist":** en handling blev sendt fra en anden adresse end den, appen er åbnet på. Åbn appen på serverens rigtige adresse, og prøv igen.
- **Serveren starter ikke med `none`:** `PANTRY_HOST` er ikke `127.0.0.1`. Brug
  `compose.tailscale.yaml`, eller gå tilbage til `token`.
- **"Ukendt adresse" med `none`:** adressen står ikke i `PANTRY_ALLOWED_HOSTS`. Tilføj den, og
  genstart.

### Indkøb uden forbindelse

Åbn Indkøb med net, inden du går i butikken. Appen gemmer den viste liste på telefonen, når den
kører over HTTPS. Du kan læse listen, tilføje en linje og sætte kryds uden net. Ændringer sendes,
når du åbner Pantry igen med net. Et tryk på **Læg på lager** kræver net og gør de afkrydsede
linjer til lagervarer. Hvis flere produkter passer, beder appen dig vælge. Andre sider kræver net.

### I Home Assistant

Pantry til Home Assistant åbnes fra sidemenuen. Home Assistant står for adgang, og navnet fra
Home Assistant vises i historikken, når det følger med. Appen bruger sit eget Pantry-lager.
Den installerbare webapp og offline-indkøb er tilgængelige på en selvstændig Pantry-server.
MCP kræver sin egen forbindelse. Ingress giver adgang til brugerfladen.
