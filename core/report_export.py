"""Generate a user download from the already published logical tables."""
from io import BytesIO
import math
import re
from xml.sax.saxutils import escape
import zipfile


_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BAD_SHEET_CHARS = re.compile(r"[\\/*?:\[\]]")
_COL_LETTERS: list[str] = []

_RELS_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="xl/workbook.xml"/></Relationships>'
)

_STYLES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '</styleSheet>'
)


def _col_letters(index: int) -> str:
    while len(_COL_LETTERS) <= index:
        n = len(_COL_LETTERS) + 1
        label = ""
        while n:
            n, rem = divmod(n - 1, 26)
            label = chr(65 + rem) + label
        _COL_LETTERS.append(label)
    return _COL_LETTERS[index]


def _unique_sheet_name(title, used: set[str]) -> str:
    base = _BAD_SHEET_CHARS.sub("_", _ILLEGAL_XML.sub("", str(title or ""))).strip("'") or "报表"
    safe = base[:31]
    counter = 1
    while safe.casefold() in used:
        counter += 1
        suffix = f"_{counter}"
        safe = base[:31 - len(suffix)] + suffix
    used.add(safe.casefold())
    return safe


def _write_sheet_xml(rows) -> bytes:
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    ]
    append = parts.append
    for row_index, row in enumerate(rows, 1):
        cells = []
        cell_append = cells.append
        for col_index, value in enumerate(row):
            if value is None or value == "":
                continue
            ref = f"{_col_letters(col_index)}{row_index}"
            if isinstance(value, bool):
                cell_append(f'<c r="{ref}" t="b"><v>{1 if value else 0}</v></c>')
            elif isinstance(value, (int, float)):
                if math.isfinite(value):
                    cell_append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                text = _ILLEGAL_XML.sub("", str(value)).replace("\r\n", "\n").replace("\r", "\n")
                escaped = escape(text)
                if text[:1].isspace() or text[-1:].isspace() or "  " in text or "\n" in text or "\t" in text:
                    cell_append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escaped}</t></is></c>')
                else:
                    cell_append(f'<c r="{ref}" t="inlineStr"><is><t>{escaped}</t></is></c>')
        if cells:
            append(f'<row r="{row_index}">{"".join(cells)}</row>')
    append("</sheetData></worksheet>")
    return "".join(parts).encode("utf-8")


def workbook_bytes(tables) -> bytes:
    """Build a minimal OOXML .xlsx directly using stdlib zipfile + inlineStr XML."""
    buffer = BytesIO()
    used: set[str] = set()
    names: list[str] = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for index, (title, rows) in enumerate(tables, 1):
            names.append(_unique_sheet_name(title, used))
            archive.writestr(f"xl/worksheets/sheet{index}.xml", _write_sheet_xml(rows))
        if not names:
            names.append("Sheet")
            archive.writestr("xl/worksheets/sheet1.xml", _write_sheet_xml(()))
        sheet_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(names) + 1)
        )
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            f"{sheet_overrides}</Types>"
        )
        wb_sheets = "".join(
            f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>'
            for i, name in enumerate(names, 1)
        )
        styles_rid = len(names) + 1
        wb_rels = "".join(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(names) + 1)
        ) + (
            f'<Relationship Id="rId{styles_rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            'Target="styles.xml"/>'
        )
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", _RELS_XML)
        archive.writestr("xl/styles.xml", _STYLES_XML)
        archive.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{wb_sheets}</sheets></workbook>",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{wb_rels}</Relationships>",
        )
    return buffer.getvalue()
