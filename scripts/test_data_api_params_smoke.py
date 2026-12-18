#!/usr/bin/env python3
"""Smoke test params (không cần pytest)."""

from app.data_api import params


def main() -> None:
    assert params.normalize_date("2025-06-01") == "2025-06-01"
    assert params.normalize_locale("VI") == "vi"
    bbox = params.parse_bbox("105.5,10.2,106.0,11.0")
    assert params.bbox_cache_string(bbox) == "105.500000,10.200000,106.000000,11.000000"
    print("ok")


if __name__ == "__main__":
    main()