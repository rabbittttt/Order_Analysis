"""Generate a user download from the already published logical tables."""
from io import BytesIO
import re


def workbook_bytes(tables):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    data = BytesIO()
    book = Workbook(write_only=True)
    used = set()
    for title, rows in tables:
        base = re.sub(r"[\\/*?:\[\]]", "_", title).strip("'") or "报表"
        safe = base[:31]
        i = 1
        while safe.casefold() in used:
            i += 1
            suffix = f"_{i}"
            safe = base[:31-len(suffix)] + suffix
        used.add(safe.casefold())
        sheet = book.create_sheet(safe)
        for row in rows:
            cells = []
            for value in row:
                if isinstance(value, str):
                    cell = WriteOnlyCell(sheet, value=value)
                    cell.data_type = "s"  # Never execute imported labels as formulas.
                    cells.append(cell)
                else:
                    cells.append(value)
            sheet.append(cells)
    book.save(data)
    return data.getvalue()
