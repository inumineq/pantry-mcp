# Pantry-appen

Pantry-appen er en webapp, som din egen Pantry-server leverer. Den åbner i telefonens browser og
kan lægges på hjemmeskærmen som en app. Du skal ikke bruge App Store eller Google Play. Med appen
registrerer, scanner og tæller du varer uden at åbne Claude. Appen og Claude læser og skriver de
samme data.

Adressen er `/app/` på din server, fx `https://pantry.<dit-tailnet>.ts.net/app/`. `/` sender
videre til `/app/`.

## Hvad appen kan

| Side | Indhold |
| --- | --- |
| Oversigt | Varer, der snart udløber, antal varer pr. zone, hvor mange varer der er under baseline, og et link til historikken. |
| Zone | Varerne i en zone, grupperet efter kategori, med farve for holdbarhed. Pr. vare: brugt, halvt, flyt til anden zone og kassér med årsag. |
| Tilføj | Ny vare med mængde, enhed, zone, holdbarhed og kategori. Navnefeltet foreslår kendte varer. Scanner stregkoder. |
| Indkøb | Varer under baseline med manglende mængde. Kryds af, og kopiér listen. |
| Bekræft | Madplanens åbne spørgsmål: blev retten lavet, og hvor meget blev der brugt? |
| Optæl | Gå en zone igennem vare for vare: stadig der, væk eller ny mængde. |
| Historik | De seneste 100 hændelser med kilde (Claude, appen, import, madplan) og kasserede varer pr. måned. |

Alt, du gør i appen, står i historikken med appen som kilde.

## Adgang

`PANTRY_APP_AUTH` bestemmer, hvordan appen beskyttes.

### `token` (standard)

Appen accepterer enten headeren `Authorization: Bearer <PANTRY_TOKEN>` eller en cookie, som
browseren får fra login-linket:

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

Uden `PANTRY_TOKEN` (kun muligt, når du selv kører `pantry-mcp serve` på `127.0.0.1`) kan appen kun
åbnes på serveren selv.

### `none`

Ingen login. Alle, der kan nå serveren, kan bruge appen. `/mcp` og `/api/v1` kræver stadig
tokenet.

Serveren starter kun med `none`, når `PANTRY_HOST=127.0.0.1`, dvs. når Pantry kun kan nås gennem en
proxy på samme maskine. I praksis betyder det sidecar-varianten `compose.tailscale.yaml` med
`serve.json`. Adgangen til dit tailnet er så adgangskontrollen.

Brug ikke `none` sammen med Tailscale Funnel (`serve.funnel.json`): så er appen åben for hele
internettet.

## På hjemmeskærmen

Åbn appen i telefonens browser (efter login-linket, hvis du bruger `token`), og:

- iPhone (Safari): Del → Føj til hjemmeskærm.
- Android (Chrome): menuen → Føj til startskærm (eller Installer app).

Appen åbner derefter på `/app/` uden adresselinje.

Beder appen på hjemmeskærmen om login, selvom browseren er logget ind, har den sine egne cookies.
Det kan ske på iPhone. Brug så et bogmærke i browseren i stedet, eller `PANTRY_APP_AUTH=none` på dit
tailnet.

## Kiosk-mode

Til en skærm eller tablet på væggen i køkkenet:

```text
https://pantry.<dit-tailnet>.ts.net/app/?kiosk=1
```

`?kiosk=1` skjuler menuen nederst og gør teksten større. På oversigten genindlæses siden hvert
5. minut. Parameteren gælder kun for den side, den står på: trykker du dig videre til en zone,
vises den almindelige visning. Med `token` skal enheden have åbnet login-linket først.

## Stregkodescanner

På siden Tilføj: tryk **Scan stregkode**, og hold stregkoden foran kameraet. Scanneren læser
EAN-13, EAN-8, UPC-A og UPC-E. Den bruger browserens indbyggede stregkodelæser, hvor den findes,
og ellers et medfølgende bibliotek (ZXing).

En fundet stregkode slås op:

1. først i dine egne varer,
2. derefter i [Open Food Facts](https://world.openfoodfacts.org), medmindre `OFF_LOOKUP=false`.

Navn, kategori og en foreslået zone udfyldes. Er stregkoden ukendt, skriver du navnet selv. Næste
gang genkendes den.

Kameraet kræver HTTPS (eller `localhost`) og din tilladelse i browseren. På `http://`-adresser
skriver appen "Kameraet er ikke tilgængeligt her (kræver HTTPS)". Med Tailscale og `serve.json` har
du HTTPS ([tailscale.md](tailscale.md#https-med-servejson)).

## Fejlfinding

- **"Log ind":** åbn login-linket på denne enhed.
- **"Forkert login-link":** tokenet i linket passer ikke med `PANTRY_TOKEN`. Bed om et nyt link.
- **"Afvist":** en handling blev sendt fra en anden adresse end den, appen er åbnet på. Åbn appen på serverens rigtige adresse, og prøv igen.
- **Serveren starter ikke med `none`:** `PANTRY_HOST` er ikke `127.0.0.1`. Brug
  `compose.tailscale.yaml`, eller gå tilbage til `token`.
