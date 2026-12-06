"""
FICTIONAL test fixtures in the official SST file layout.

Every rate, jurisdiction code and name here is made up for automated tests.
None of it is real Minnesota tax information and it is never published.
"""
import csv
import io
import zipfile

STATE_RATE = "0.05"  # deliberately NOT Minnesota's real state rate


def rate_rows():
    return [
        ["MN", "45", "27", STATE_RATE, STATE_RATE, STATE_RATE, STATE_RATE, "20200101", "29991231"],
        ["MN", "00", "901", "0.005", "0.005", "0.005", "0.005", "20200101", "29991231"],
        # Fictional city rate that increases on 2027-01-01 (tests future rates)
        ["MN", "01", "99001", "0.01", "0.01", "0.01", "0.01", "20200101", "20261231"],
        ["MN", "01", "99001", "0.015", "0.015", "0.015", "0.015", "20270101", "29991231"],
        # Fictional special district
        ["MN", "63", "88001", "0.0025", "0.0025", "0.0025", "0.0025", "20200101", "29991231"],
    ]


def boundary_row(kind, begin, end, zip5="", plus4="", zip_lo="", ext_lo="", zip_hi="", ext_hi="",
                 county="901", place="", specials=(), city=""):
    r = [""] * 91
    r[0], r[1], r[2] = kind, begin, end
    r[14], r[15], r[16] = city, zip5, plus4
    r[17], r[18], r[19], r[20] = zip_lo, ext_lo, zip_hi, ext_hi
    r[22], r[23], r[24], r[25] = "27", "27", county, place
    for i, (src, code, atype) in enumerate(specials):
        j = 29 + i * 3
        r[j], r[j + 1], r[j + 2] = src, code, atype
    return r


A_CITY = dict(place="99001", city="TESTVILLE")
TRANSIT = (("ST", "88001", "63"),)


def boundary_rows():
    B, E = "20200101", "29991231"
    return [
        # 55991: one rate area for the whole ZIP
        boundary_row("4", B, E, zip_lo="55991", ext_lo="0001", zip_hi="55991", ext_hi="9999", **A_CITY),
        # 55992: split ZIP -> needs ZIP+4
        boundary_row("4", B, E, zip_lo="55992", ext_lo="0001", zip_hi="55992", ext_hi="4999", **A_CITY),
        boundary_row("4", B, E, zip_lo="55992", ext_lo="5000", zip_hi="55992", ext_hi="9999", specials=TRANSIT),
        # 55993: ZIP+4 1234 is split at the address level -> official calculator
        boundary_row("4", B, E, zip_lo="55993", ext_lo="0001", zip_hi="55993", ext_hi="9999", **A_CITY),
        boundary_row("A", B, E, zip5="55993", plus4="1234", specials=TRANSIT),
        # 55994: differs only by a place with no tax -> same breakdown, not ambiguous
        boundary_row("4", B, E, zip_lo="55994", ext_lo="0001", zip_hi="55994", ext_hi="4999", place="99002"),
        boundary_row("4", B, E, zip_lo="55994", ext_lo="5000", zip_hi="55994", ext_hi="9999"),
        # 55995: only a 5-digit record
        boundary_row("Z", B, E, zip_lo="55995", zip_hi="55995", **A_CITY),
        # 55996: boundary moves into the city on 2027-01-01
        boundary_row("4", B, "20261231", zip_lo="55996", ext_lo="0001", zip_hi="55996", ext_hi="9999"),
        boundary_row("4", "20270101", E, zip_lo="55996", ext_lo="0001", zip_hi="55996", ext_hi="9999", **A_CITY),
    ]


def to_csv_bytes(rows):
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return buf.getvalue().encode("utf-8")


def to_zip(name, rows):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name + ".csv", to_csv_bytes(rows))
    return buf.getvalue()
