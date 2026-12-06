#!/usr/bin/env python3
"""
Diagnostic: print the structure of the MN DOR "Sales Tax Rate Spreadsheet"
(mn-zip-code-search-YYYYqN.xlsx) so you can confirm what it contains.

The app's data pipeline uses the official Minnesota rate and boundary files
instead, because they have a published, stable record layout, explicit
effective dates on every record, and jurisdiction codes for reporting.
This script is for transparency and spot-checking only.

Usage:
    pip install openpyxl
    python scripts/inspect_spreadsheet.py               # finds and downloads the current file
    python scripts/inspect_spreadsheet.py path/to/file.xlsx
"""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main():
    import openpyxl
    if len(sys.argv) > 1:
        blob = Path(sys.argv[1]).read_bytes()
        src = sys.argv[1]
    else:
        from update_data import find_mn_links, http_get
        links = find_mn_links()
        src = links.get("zipSpreadsheet")
        if not src:
            sys.exit("Could not find the ZIP code spreadsheet link on the MN DOR page")
        blob = http_get(src)
    print(f"Source: {src}  ({len(blob):,} bytes)")
    wb = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
    for ws in wb.worksheets:
        print(f"\n=== Sheet: {ws.title!r}  dims={ws.dimensions}")
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= 15:
                break
            print("  ", [v for v in row])


if __name__ == "__main__":
    main()
