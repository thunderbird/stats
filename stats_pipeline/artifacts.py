"""Validate and serialize the ATN aggregation files."""

import csv
import io
import logging


GROUPS = {"app": "app", "locale": "locale", "appos": "os", "status": "status", "version": "version"}
SEPARATORS = frozenset("\t\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029\x00")


def valid_row(row, day, columns, count_column=-2):
    if len(row) != columns or row[0] != day:
        return False
    if any(not isinstance(value, str) or SEPARATORS.intersection(value) for value in row):
        return False
    try:
        return int(row[count_column]) >= 0
    except ValueError:
        return False


def clean_rows(rows, day, columns, count_column=-2):
    accepted = [row for row in rows if valid_row(row, day, columns, count_column)]
    rejected = len(rows) - len(accepted)
    if rejected:
        logging.warning("Discarded %s malformed rows for %s (%s columns)", rejected, day, columns)
    if not accepted:
        raise ValueError(f"No usable log rows for {day} ({columns} columns)")
    return accepted


def tsv(rows):
    out = io.StringIO()
    csv.writer(
        out, delimiter="\t", quoting=csv.QUOTE_NONE, escapechar="!", lineterminator="\r\n"
    ).writerows(rows)
    return out.getvalue().encode()
