# HandleMCP-ordreformat (fase 0)

Afklaret december 2026 mod HandleMCP 2.x og nemlig. Eksemplerne er generiske.

## `get_orders(store)`

```json
{"store": "nemlig", "id": "<ordre-id>", "status": "status 3", "total": "123.45",
 "placed_at": null, "delivery_start": "2026-11-29T07:00:00", "delivery_end": "2026-11-29T11:00:00",
 "lines": []}
```

- `status` er en uigennemsigtig streng ("status 0" = kommende, "status 3" = leveret, så vidt det kan ses). Pantry fortolker den ikke.
- `placed_at` er tom. `delivery_start` er den bedste dato for, hvornår varerne kom ind.
- `lines` er altid tom her. Linjerne kræver `get_order`.

## `get_order(store, order_id)`

```json
{"lines": [
  {"product_id": "<produkt-id>", "name": "Kokosmælk 17-19% øko.", "quantity": 3, "line_total": "30.00"},
  {"product_id": "<produkt-id>", "name": "Letmælk 1,5% øko.",     "quantity": 1, "line_total": "10.00"}
]}
```

| Felt | Findes | Bemærkning |
| --- | --- | --- |
| produkt-id | ja | Butikkens id. Stabil nøgle til matching: `aliases(kind='store_ref', value='handle:nemlig:<id>')` |
| navn | ja | Ofte med "øko." som suffiks |
| antal | ja | Antal pakker, ikke mængde i enheden |
| pris | ja | `line_total` for hele linjen, ikke stykpris |
| EAN | **nej** | |
| enhed / pakkestørrelse | **nej** | |
| kategori | **nej** | |
| holdbarhed | **nej** | |

Ordrer indeholder også ikke-fødevarer (tandpasta, rengøring). `import_items` skal kunne springe linjer over.

## `search_products(query, stores)`

Giver `brand`, `size` ("0,40 l / Mærke"), `unit` ("l"), `category` ("Kolonial") og `ean`.
For nemlig er `ean` i praksis `null`. EAN er derfor et sjældent supplement, ikke en nøgle.

## Konsekvenser for Pantry

1. Produktmatching sker i rækkefølgen: `store_ref`-alias → EAN → navn/alias (FTS5).
2. `import_items` tager neutrale linjer: `{name, quantity, product_ref?, ean?, unit?, category?, best_before?}`.
   Enhed er som standard `pakke`, når kilden ikke angiver en.
3. Kategori og pakkestørrelse kan Claude berige med `search_products` før import; det er valgfrit.
4. Lokationsforslag bygger på kategori og tidligere placering af samme produkt, ikke på kildedata.
