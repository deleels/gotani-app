"""One CSV writer for every export, so a download opens cleanly in Excel.

Every file starts with the UTF-8 marker (BOM) so Excel reads accents and symbols correctly. The file follows
the downloading user's language, like Excel's own list separator: Indonesian `;` and `1,5`, English `,` and
`1.5`. Number cells carry no thousands separator. `machine=True` keeps `,` and `1.5` for statistics software
(the trial CSV).
"""

import csv
import io
import zipfile
from decimal import Decimal

from django.http import HttpResponse
from django.utils import translation

BOM = "﻿"


def csv_format(machine: bool = False) -> tuple[str, str]:
    """(delimiter, decimal mark) for the active language; machine format is always (',', '.')."""
    if machine or (translation.get_language() or "id").startswith("en"):
        return ",", "."
    return ";", ","


def csv_cell(value, decimal: str = "."):
    """A number cell in plain digits with the given decimal mark; anything else unchanged."""
    if isinstance(value, bool) or not isinstance(value, (Decimal, float)):
        return value
    text = format(value if isinstance(value, Decimal) else Decimal(repr(value)), "f")
    return text.replace(".", decimal) if decimal != "." else text


def write_csv(out, rows, *, machine: bool = False) -> None:
    """The BOM, then one line per row in the language's separators, into a text stream."""
    delimiter, decimal = csv_format(machine)
    out.write(BOM)
    writer = csv.writer(out, delimiter=delimiter)
    for row in rows:
        writer.writerow([csv_cell(v, decimal) for v in row])


def csv_response(filename: str, rows, *, machine: bool = False) -> HttpResponse:
    """An attachment response with the BOM, the language's separators and one line per row."""
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    write_csv(response, rows, machine=machine)
    return response


def zip_csv_response(filename: str, tables: dict) -> HttpResponse:
    """A ZIP attachment holding one CSV per {file name: rows}, each written like `csv_response`."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, rows in tables.items():
            text = io.StringIO()
            write_csv(text, rows)
            zf.writestr(name, text.getvalue().encode("utf-8"))
    response = HttpResponse(buffer.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
