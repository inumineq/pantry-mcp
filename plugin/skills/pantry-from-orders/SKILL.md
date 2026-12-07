---
name: pantry-from-orders
description: Fyld Pantrys lager fra husstandens seneste netordrer via HandleMCP. Henter ordrerne, viser dem som en import med dry_run, spørger hvad der er tilbage, og importerer kun det, brugeren bekræfter. Brug den, når brugeren vil komme i gang med Pantry, fylde et tomt lager, eller lægge de seneste ordrer fra nemlig eller en anden netbutik på lager.
---

# Lager fra de seneste netordrer

Husstanden har allerede købt det meste af lageret på nettet. Brug ordrerne som udkast, og lad
brugeren godkende de varer og mængder, der skal på lager.

## 1. Tjek tools

Tool-navne kan have et præfiks fra klienten. Match på navnets slutning.

- Pantry: `import_items`. Mangler det, så sig, at Pantry ikke er forbundet, og stop.
- HandleMCP: `get_orders` og `get_order`. Mangler de, så sig, at skillen kræver HandleMCP, og
  foreslå startpakken i Pantry-appen i stedet (Lager → Startpakke). Stop.

## 2. Hent ordrerne

1. Find butikken i samtalen. Spørg kun, hvis den ikke fremgår.
2. Kald `get_orders(store)`. Vælg de ordrer, hvis `delivery_start` ligger inden for de seneste 14
   dage og før nu, højst 3, nyeste først. `placed_at` er tom, og `status` kan ikke tolkes, så
   `delivery_start` er ordrens dato. Er der ingen, så tilbyd den seneste leverede ordre.
3. Kald `get_order(store, order_id)` for hver valgt ordre. Linjerne findes kun her.

## 3. Byg importen

Hver ordrelinje bliver til én linje til `import_items`:

| Fra `get_order` | Til `import_items` |
| --- | --- |
| `name` | `name` |
| `quantity` | `quantity` (antal pakker) |
| `product_id` | `product_ref` |
| `line_total` | udelades. Pantry gemmer ingen beløb. |
| (findes ikke) | `category` ud fra navnet: Frost, Mejeri, Kød, Fisk, Frugt og grønt eller Kolonial. Den styrer zoneforslaget. |

Sæt `skip: true` på ikke-fødevarer som rengøring og tandpasta, medmindre brugeren vil have dem på
lager. Kald derefter `import_items` én gang pr. ordre med `source` "handle:<butik>", ordrens id som
`external_ref` og `dry_run` true. Svarer Pantry, at ordren allerede er importeret, så spring den
over og nævn det i én sætning.

Eksempel med en opdigtet ordre:

```json
{"source": "handle:nemlig", "external_ref": "ORDRE-1001", "dry_run": true,
 "lines": [{"name": "Letmælk 1,5%", "quantity": 2, "product_ref": "100001", "category": "Mejeri"},
           {"name": "Opvasketabs", "quantity": 1, "product_ref": "100002", "skip": true}]}
```

## 4. Spørg: "Det her købte I. Hvad er der endnu?"

Vis dry_run-svaret som én kort liste pr. zone (`location`) med navn og antal, og skriv ordrens
dato ved varer fra en ældre ordre. Markér friske varer fra køleskabet i en ordre over en uge gammel
som brugt på forhånd, så brugeren kun retter undtagelserne. Grove svar er nok: "alt i fryseren er
der", "mælken er drukket", "halvdelen af kyllingen".

Ret linjerne efter svaret:

- Brugt eller væk: `skip: true`.
- Noget tilbage: sæt `quantity` til det, der er tilbage, fx 0,5.
- Forkert zone: `location_overrides`.
- Status `ambiguous`: vis kandidaterne, spørg, og sæt det valgte `product_id` på linjen.
- Status `new`, og lageret har en vare med et kortere navn med de samme ord, fx "Letmælk" fra
  startpakken: spørg, om det er samme vare. Er det, så sæt dens `product_id`, som `search_stock`
  viser.
- Et svar om en hel gruppe bekræfter alle varerne i gruppen. Vis de linjer, der stadig mangler
  et svar, og bed brugeren godkende eller springe dem over som gruppe. Vent, til hele ordren er
  afklaret. Sæt `skip: true` på de linjer, brugeren beder om at springe over.

## 5. Importér det bekræftede

Kald `import_items` igen med `dry_run` false for de ordrer, hvor brugeren har bekræftet mindst
én vare, eller udtrykkeligt har sagt, at alt er brugt. I sidste fald markeres alle linjer som
sprunget over, så ordren ikke foreslås igen.

Svar med én linje pr. zone om, hvad der kom på lager. Spørg til sidst én gang, om nogle af
varerne altid skal være hjemme. Sæt dem i så fald på baseline med `manage_baseline` (action "add",
navnet, `min_quantity` og `unit` fra lagervaren).
