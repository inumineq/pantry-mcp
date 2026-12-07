# Pantry-appen

Pantry-appen er en webapp, som din egen Pantry-server leverer. Den åbner i telefonens browser og
kan lægges på hjemmeskærmen som en app. Du skal ikke bruge App Store eller Google Play. Med appen
registrerer, scanner og tæller du varer uden at åbne jeres AI-assistent. Appen og assistenten læser
og skriver de samme data.

Adressen er `/app/` på din server, fx `https://pantry.<dit-tailnet>.ts.net/app/`. `/` sender
videre til `/app/`.

## Hvad appen kan

Menuen nederst har fem punkter: Lager, Indkøb, Tilføj, Bekræft og Optæl.

| Side | Indhold |
| --- | --- |
| Lager | Varer, der snart skal bruges, antal varer pr. zone og genveje til resten: Pak en levering ud, startpakken, historikken og introduktionen. De zoner, I holder styr på, står først. |
| Zone | Varerne i en zone, grupperet efter kategori, med farve for holdbarhed. Hver vare har knapperne Brugt og Halvt. Knappen med de tre prikker åbner et ark, hvor du også kan flytte varen til en anden zone eller kassere den med årsag. |
| Tilføj | Ny vare med mængde, enhed, zone, holdbarhed og kategori. Navnefeltet foreslår kendte varer. Scanner stregkoder. |
| Pak en levering ud | Flere varer i træk. Scan eller skriv en vare, tjek mængde og zone, og tryk Næste vare. Til sidst viser appen, hvad der blev lagt i hver zone. |
| Indkøb | Varer under baseline med manglende mængde. Kryds af, mens du handler. Krydserne huskes på telefonen. Listen kan kopieres. |
| Bekræft | Madplanens åbne spørgsmål: blev retten lavet, og hvor meget blev der brugt? |
| Optæl | Gå en zone igennem vare for vare: stadig der, væk eller ny mængde. |
| Startpakke | Almindelige basisvarer til de zoner, I holder styr på, med tillæg for børnefamilie og vegetar. Sæt flueben ved det, I har, og tryk Læg på lager. Varerne kommer på lager og på baselinen. Det, der allerede er på lager, er krydset af og lægges ikke på igen. |
| Historik | De seneste 100 hændelser med kilde (assistenten, appen, import, madplan) og kasserede varer pr. måned. |

Alt, du gør i appen, står i historikken med appen som kilde.

### Fortryd

Når du trykker Brugt, Halvt, flytter eller kasserer en vare, viser appen ændringen med det samme
og en besked med knappen **Fortryd** i fem sekunder. Først derefter sendes ændringen til serveren.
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

Appen følger samme regler som `/mcp` og `/api/v1`. Den accepterer:

- headeren `Authorization: Bearer <PANTRY_TOKEN>`,
- et OAuth-adgangstoken som bearer, når OAuth er slået til ([claude-ai.md](claude-ai.md)),
- en cookie, som browseren får ved login på `/app/login`.

Du logger ind på én af to måder: med login-linket (kræver `PANTRY_TOKEN`) eller med adgangskoden
(kræver OAuth). Cookien gælder i 400 dage for begge.

#### Login-linket

Login-linket indeholder `PANTRY_TOKEN`:

```text
https://pantry.<dit-tailnet>.ts.net/app/login?token=<PANTRY_TOKEN>
```

Sådan giver du fx din partner adgang fra telefonen:

1. Telefonen skal kunne nå serveren, fx med Tailscale-appen på samme tailnet
   ([tailscale.md](tailscale.md#andre-i-husstanden)).
2. Send login-linket ad en sikker kanal. Åbn det én gang i telefonens browser.
3. Browseren sendes videre til `/app/`, og tokenet forsvinder fra adresselinjen. Cookien gælder i
   400 dage.

Linket indeholder `PANTRY_TOKEN`. Det samme token giver fuld adgang til `/mcp` og `/api/v1`, så giv
kun linket til personer, du stoler på med hele lageret. Skifter du `PANTRY_TOKEN` og genstarter, er
alle telefoner logget ud, og alle skal have et nyt link.

#### Adgangskoden

Er OAuth slået til (`PANTRY_PUBLIC_URL` og `PANTRY_OAUTH_PASSWORD`), viser `/app/login` en formular.
Skriv `PANTRY_OAUTH_PASSWORD`, og browseren sendes videre til `/app/`. Det virker også uden
`PANTRY_TOKEN`, så en offentlig server med kun OAuth behøver ikke et statisk token for at bruge appen.

Formularen deler spærringen med OAuth-login, og spærringen gælder pr. afsender. Efter 10 forkerte
adgangskoder inden for et kvarter fra samme adresse afvises login fra den adresse i et kvarter, både
i appen og fra claude.ai. Andre kan stadig logge ind.

Bag en proxy på samme maskine (Tailscale Serve og Funnel i `compose.tailscale.yaml`, eller Caddy og
nginx foran `pantry-mcp serve`) er adressen den, proxyen skriver sidst i `X-Forwarded-For`. Sender
proxyen ikke den header, deler alle ét loft på 30 forkerte forsøg. Med `compose.yaml` kommer alle
forbindelser fra Dockers netværk og ikke fra samme maskine, så der deler alle loftet på 10.

#### Uden token og OAuth

Uden `PANTRY_TOKEN` og uden OAuth (kun muligt, når du selv kører `pantry-mcp serve` på `127.0.0.1`)
kan appen kun åbnes på serveren selv.

### Log alle ud

```bash
pantry-mcp revoke-all
```

(I Docker: `docker compose exec pantry pantry-mcp revoke-all`. Tilføj `-f compose.tailscale.yaml`
efter `docker compose` i Tailscale-varianten.)

Kommandoen skifter nøglen bag appens cookies, så alle telefoner og browsere er logget ud med det
samme, også mens serveren kører. Den sletter samtidig alle OAuth-tokens og ubrugte login-koder og
skriver, hvor mange den slettede. `PANTRY_TOKEN` virker stadig. Bagefter logger hver enhed ind igen
med login-linket eller adgangskoden.

### `none`

Ingen login. Alle, der kan nå serveren, kan bruge appen. `/mcp` og `/api/v1` kræver stadig
tokenet.

Serveren starter kun med `none`, når `PANTRY_HOST=127.0.0.1`, dvs. når Pantry kun kan nås gennem en
proxy på samme maskine, og `PANTRY_PUBLIC_URL` ikke er sat. I praksis betyder det sidecar-varianten
`compose.tailscale.yaml` med `serve.json`. Adgangen til dit tailnet er så adgangskontrollen.

Brug ikke `none` sammen med Tailscale Funnel (`serve.funnel.json`), heller ikke uden
`PANTRY_PUBLIC_URL`: så er appen åben for hele internettet. Serveren kan ikke selv se, om Funnel er
slået til.

## På hjemmeskærmen

Åbn appen i telefonens browser (log ind først, hvis du bruger `token`), og:

- iPhone og iPad (Safari): tryk på Del, og vælg Føj til hjemmeskærm.
- Android (Chrome): åbn menuen, og vælg Føj til startskærm eller Installér app. Tilbyder Chrome
  selv at installere appen, viser introduktionen også knappen **Installér nu**.

Appen åbner derefter på `/app/` uden adresselinje, i lyst eller mørkt udseende efter telefonens
indstilling. Holder du fingeren på ikonet, er der på Android genveje til Tilføj vare, Pak en levering ud og Indkøb.

Appen virker kun, mens telefonen kan nå serveren. Den gemmer ikke lageret på telefonen.

Beder appen på hjemmeskærmen om login, selvom browseren er logget ind, har den sine egne cookies.
Det kan ske på iPhone. Brug så et bogmærke i browseren i stedet, eller `PANTRY_APP_AUTH=none` på dit
tailnet.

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
når stregkoden står på højkant. Når koden er læst, bliver rammen grøn, telefonen vibrerer og
bipper, og scanneren lukker.

Scanneren bruger browserens indbyggede stregkodelæser (`BarcodeDetector`), hvor den findes. Det
gør den i Chrome på Android. Ellers bruger den et medfølgende bibliotek (ZXing), fx i Safari på
iPhone. Vil du tvinge biblioteket, så tilføj `?scanner=zxing` til adressen, fx
`/app/tilfoej?scanner=zxing`. Det er nyttigt, hvis den indbyggede læser driller på en bestemt
telefon.

Kan kameraet det, viser scanneren knapperne **Lys** (lommelygte) og **2×** (zoom). På mange
telefoner findes de ikke, især på iPhone.

Under kamerabilledet kan du altid skrive nummeret under stregkoden i hånden.

En fundet stregkode slås op:

1. først i dine egne varer,
2. derefter i [Open Food Facts](https://world.openfoodfacts.org), medmindre `OFF_LOOKUP=false`.

Navn, kategori og en foreslået zone udfyldes. Er stregkoden ukendt, skriver du navnet selv. Næste
gang genkendes den.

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

- **"Log ind":** åbn login-linket på denne enhed, eller log ind med adgangskoden på `/app/login`, hvis
  OAuth er slået til. Har nogen kørt `pantry-mcp revoke-all`, skal alle logge ind igen.
- **"Forkert login-link":** tokenet i linket passer ikke med `PANTRY_TOKEN`. Bed om et nyt link.
- **"For mange forkerte forsøg. Vent et kvarter.":** spærringen efter forkerte adgangskoder. Vent, eller
  genstart serveren.
- **"Afvist":** en handling blev sendt fra en anden adresse end den, appen er åbnet på. Åbn appen på serverens rigtige adresse, og prøv igen.
- **Serveren starter ikke med `none`:** `PANTRY_HOST` er ikke `127.0.0.1`. Brug
  `compose.tailscale.yaml`, eller gå tilbage til `token`.
