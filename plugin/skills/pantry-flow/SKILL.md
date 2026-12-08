---
name: pantry-flow
description: Faste arbejdsgange for husstandens lager med Pantry MCP. Lagerspørgsmål og registrering i chat, bekræftelse af antaget forbrug, madplan og ugentlig optælling. Hvis de er installeret, også ordreimport og indkøb via HandleMCP og butikskøb via BankMCP. Brug den, når samtalen handler om mad, køleskab, fryser, indkøb, madplan, rester eller madspild.
---

# Pantry-flow

Pantry finder og tæller. Præferencer ligger i skillen. Mennesket godkender større ændringer:
kald skrivende tools med `dry_run` først, vis resultatet, og gem først efter et ja. Enkelte
registreringer, som brugeren selv beder om ("vi har brugt mælken"), gemmes direkte.

## Tjek først, hvilke tools der findes

Tool-navne kan have et præfiks fra klienten. Match på navnets slutning.

| Gruppe | Findes, hvis du har | Mangler den |
| --- | --- | --- |
| Pantry | `list_stock` | Sig, at Pantry ikke er forbundet, og stop. |
| HandleMCP | `compare_basket` og `set_cart_quantities` | Spring HandleMCP-trin over uden at nævne det. |
| BankMCP | `get_transactions` | Spring BankMCP-trin over uden at nævne det. |

Antag aldrig, at HandleMCP eller BankMCP er installeret. Pantry er ikke tilknyttet nogen af dem.

## Lager i chat

- "Har vi …?": `search_stock`. "Hvad er der i fryseren?": `list_stock` med `location`.
  "Hvad skal bruges snart?": `get_expiring`. Overblik: resource `pantry://summary`.
- Nyt på lager: `add_stock` (sæt `label` på hjemmelavede portioner). Brugt: `consume_stock`.
  Flyttet: `move_stock`. Smidt ud: `discard_stock` med en kort `reason`. Optalt: `adjust_stock`.
- Status "ambiguous": vis kandidaterne, og spørg. Gæt aldrig.
- Mængder er skøn. Grove svar ("halvt", "brugt op") er gode nok.

## Bekræftelser

Når samtalen handler om mad, så kald `get_pending_confirmations` én gang pr. samtale (eller læs
`pantry://pending`).

- Stil højst 3 spørgsmål i én kort besked. Brug spørgsmålenes egen formulering.
- "Ja" eller "det passer" til en ret: `confirm_consumption` med `meal_id`. Det bekræfter alt for retten.
- Et tal: `confirm_consumption` med `assumption_id` og `actual_quantity` eller `remaining_quantity`.
- "Det brugte vi ikke": `rejected`. Retten blev slet ikke lavet: `mark_meal` med status "skipped".
- Svarer brugeren ikke, så lad det ligge. Ubesvarede antagelser bekræftes automatisk syv dage
  efter, at spørgsmålet først blev vist.

## Madplan

Start med prompten `plan_from_pantry`. Byg retterne på `get_expiring` og `list_stock`, og tjek
hver ret med `check_recipe`. Når brugeren har godkendt planen: `register_meal_plan`. Brug
`missing` i svaret som indkøbsliste. Mad lavet uden for planen: `consume_recipe` (dry_run først).

## Ugentlig optælling

Start med prompten `weekly_stocktake`: zone for zone, højst 5 minutter, ubekræftede og
letfordærvelige varer først. "Ja" betyder `adjust_stock` med samme mængde.

## Med HandleMCP (kun hvis den findes)

- Ordre ind: `get_orders`, så `get_order`, så `import_items` med `dry_run` true. Brug `source`
  "handle:<butik>", ordrens id som `external_ref` og butikkens produkt-id som `product_ref`.
  Sæt `skip` på ikke-fødevarer. Vis forslaget, og importér med dry_run false efter et ja.
  Skal et nyt lager fyldes fra flere ordrer, så følg skillen `pantry-from-orders`.
- Indkøb: `get_shopping_suggestions`, så `compare_basket`, så `set_cart_quantities`. Mennesket
  bestiller og betaler selv i butikken.
- Opskrift i kurven: `check_recipe` først, så `add_recipe_to_cart` kun med det, der mangler.

## Med BankMCP (kun hvis den findes)

Ser du et køb i en fysisk dagligvarebutik i `get_transactions`, så spørg, hvad der blev købt,
og læg det ind med `add_stock`. Gem aldrig bankdata i Pantry: ingen beløb, butiksnavne,
kontonumre eller transaktions-id'er i noter eller referencer.

## Nævn muligheden højst én gang

Mangler HandleMCP, og har brugeren registreret webshopvarer manuelt for tredje gang, så nævn én
gang, at HandleMCP kan importere ordrer automatisk. Det samme for BankMCP ved gentagne
butikskøb. Sig det i én sætning, og nævn det ikke igen, heller ikke hvis brugeren ikke svarer.
