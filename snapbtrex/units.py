# SPDX-License-Identifier: BSD-2-Clause
"""Parsing and formatting of sizes, rates and ages given on the command line"""

import re

_BINARY = {"": 0, "k": 1, "m": 2, "g": 3, "t": 4}

_AGE = {
    "": 1,
    "s": 1,
    "m": 60,
    "h": 60 * 60,
    "d": 24 * 60 * 60,
    "w": 7 * 24 * 60 * 60,
    "y": (52 * 7 + 1) * 24 * 60 * 60,  # year = 52 weeks + 1 or 2 days
}


def _parse(value, pattern, what):
    m = re.fullmatch(pattern, str(value), re.IGNORECASE)
    if not m:
        raise ValueError(f"invalid {what}: {value!r}")
    number, unit = m.groups()
    return number, unit.lower()


def parse_size(value):
    """Parse a size like '100', '15M' or '2G' to bytes.

    Suffixes K, M, G and T mean *1024, *1024**2, ...
    """
    number, unit = _parse(value, r"([0-9]+)([kmgt]?)", "size")
    return int(number) * 1024 ** _BINARY[unit]


def parse_rate(value):
    """Parse a rate limit like '0', '500k' or '1.5M' to bytes per second.

    Suffixes k, m, g and t mean *1024, *1024**2, ... 0 means no limit.
    """
    number, unit = _parse(value, r"\s*([0-9]+(?:\.[0-9]+)?)\s*([kmgt]?)\s*", "rate")
    return int(float(number) * 1024 ** _BINARY[unit])


def parse_age(value):
    """Parse an age like '3600', '12h' or '20w' to seconds.

    Suffixes s, m, h, d, w and y mean seconds, minutes, hours, days, weeks
    and years (52 weeks + 1 day).
    """
    number, unit = _parse(value, r"([0-9]+)([smhdwy]?)", "age")
    return int(number) * _AGE[unit]


def format_bytes(n):
    """Format a number of bytes for humans, e.g. 1.5MiB"""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return None  # not reached
