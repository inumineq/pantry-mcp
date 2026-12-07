"""MCP-værktøjer. Hvert modul ejes af én arbejdspakke og eksporterer `register(server, ctx)`.

Tools er tynde: de oversætter argumenter, kalder en funktion i `pantry_mcp.services`
og pakker svaret med `guarded`. Forretningslogik hører til i services.
"""

import inspect
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Annotated, Any

from pydantic import BeforeValidator, Field, FiniteFloat, SkipValidation, ValidationError, validate_call

from pantry_mcp.config import Settings
from pantry_mcp.domain import Ambiguous, PantryError, ambiguous, error


def _decimal_comma(value: Any) -> Any:
    return value.strip().replace(",", ".") if isinstance(value, str) else value


# Mængder i alle tools. Folk og modeller skriver "2,5", så tekst med decimalkomma er et tal. Grænsen
# står før BeforeValidator, ellers kommer den ikke med i JSON-skemaet som exclusiveMinimum.
Quantity = Annotated[FiniteFloat, BeforeValidator(_decimal_comma)]
PositiveQuantity = Annotated[FiniteFloat, Field(gt=0), BeforeValidator(_decimal_comma)]


@dataclass
class Context:
    conn: sqlite3.Connection
    settings: Settings


def guarded(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Gør forventede fejl til strukturerede svar. Uventede fejl bobler op.

    Argumenterne valideres her i stedet for i SDK'et, så en forkert værdi giver `status: error` på
    dansk og ikke en engelsk pydantic-fejl. SDK'et ser de samme typer og laver samme JSON-skema,
    men springer selv valideringen over (`SkipValidation`)."""
    validated = validate_call(fn)

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return validated(*args, **kwargs)
        except ValidationError as e:
            return error(_danish(e))
        except Ambiguous as e:
            return ambiguous(e)
        except PantryError as e:
            return error(str(e))
        except OverflowError:
            # Et heltal ud over SQLite's eller datoernes grænser, fx get_expiring(days=10**9).
            return error("Et af tallene er for stort.")

    sig = inspect.signature(fn, eval_str=True)
    wrapper.__signature__ = sig.replace(parameters=[  # type: ignore[attr-defined]
        p if p.annotation is p.empty else p.replace(annotation=SkipValidation[p.annotation])
        for p in sig.parameters.values()
    ])
    return wrapper


_MESSAGES = {
    "missing": "mangler",
    "float_type": "skal være et tal",
    "float_parsing": "skal være et tal",
    "finite_number": "skal være et endeligt tal",
    "int_type": "skal være et heltal",
    "int_parsing": "skal være et heltal",
    "int_from_float": "skal være et heltal",
    "bool_type": "skal være true eller false",
    "bool_parsing": "skal være true eller false",
    "string_type": "skal være tekst",
    "list_type": "skal være en liste",
    "dict_type": "skal være et objekt",
    "model_type": "skal være et objekt",
    "greater_than": "skal være større end {gt}",
    "greater_than_equal": "skal være mindst {ge}",
    "less_than": "skal være mindre end {lt}",
    "less_than_equal": "må højst være {le}",
    "literal_error": "skal være {expected}",
    "too_short": "skal have mindst {min_length}",
}
_TYPE_TAGS = {"str", "int", "float", "bool"}


def _danish(exc: ValidationError) -> str:
    """"items[0].quantity skal være et tal" pr. felt. En union giver en fejl pr. type; den første vises."""
    found: dict[str, str] = {}
    for e in exc.errors(include_url=False):
        path = ""
        for part in e["loc"]:
            if isinstance(part, int):
                path += f"[{part}]"
            elif part.isidentifier() and part not in _TYPE_TAGS:
                path += f".{part}" if path else part
        ctx = {k: _plain(v) for k, v in (e.get("ctx") or {}).items()}
        template = _MESSAGES.get(e["type"])
        found.setdefault(path, template.format(**ctx) if template else e["msg"])
    return "Ugyldige argumenter: " + "; ".join(f"{path} {message}" for path, message in found.items()) + "."


def _plain(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).replace(" or ", " eller ")
