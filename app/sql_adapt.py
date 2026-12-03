"""Chuyển cú pháp SQL SQLite sang PostgreSQL (compat layer tạm)."""

import re

_UNIT = {"second": "seconds", "minute": "minutes", "hour": "hours", "day": "days",
         "month": "months", "year": "years"}


def _interval(match: "re.Match[str]") -> str:
    sign = "-" if match.group(1) == "-" else "+"
    amount, unit = match.group(2), match.group(3).lower().rstrip("s")
    return f"(CURRENT_TIMESTAMP {sign} INTERVAL '{amount} {_UNIT.get(unit, unit + 's')}')"


def adapt_sql(sql: str) -> str:
    s = sql
    # datetime('now', '-10 minutes') / datetime('now', '+1 day') -> khoảng thời gian PG.
    s = re.sub(
        r"datetime\s*\(\s*'now'\s*,\s*'([+-]?)(\d+)\s+(seconds?|minutes?|hours?|days?|months?|years?)'\s*\)",
        _interval,
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"datetime\s*\(\s*'now'\s*\)", "CURRENT_TIMESTAMP", s, flags=re.IGNORECASE)
    # date(col) = date('now')  ->  col::date = CURRENT_DATE ;  date('now') -> CURRENT_DATE
    s = re.sub(r"(?<![\w:])date\s*\(\s*([A-Za-z_][\w.]*)\s*\)", r"\1::date", s, flags=re.IGNORECASE)
    s = re.sub(r"(?<![\w:])date\s*\(\s*'now'\s*\)", "CURRENT_DATE", s, flags=re.IGNORECASE)
    s = re.sub(
        r"date\s*\(\s*f\.date\s*,\s*'weekday 0'\s*,\s*'-6 days'\s*\)",
        "(date_trunc('week', f.date::date)::date)",
        s,
        flags=re.IGNORECASE,
    )
    # Bucket tháng: f.date là DATE nên không substr được -> to_char.
    s = re.sub(r"substr\s*\(\s*f\.date\s*,\s*1\s*,\s*7\s*\)", "to_char(f.date, 'YYYY-MM')", s, flags=re.IGNORECASE)
    if re.search(r"INSERT\s+OR\s+IGNORE", s, flags=re.IGNORECASE):
        s = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", s, flags=re.IGNORECASE)
        if "on conflict" not in s.lower():
            s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    if "INSERT OR REPLACE" in s.upper():
        s = re.sub(r"INSERT\s+OR\s+REPLACE\s+INTO", "INSERT INTO", s, flags=re.IGNORECASE)
    return s


def on_conflict_suffix(sql: str) -> str:
    """Bổ sung ON CONFLICT cho INSERT đã bỏ OR IGNORE/REPLACE (heuristic)."""
    low = sql.lower()
    if "insert into awing.unlock_grants" in low or "insert into unlock_grants" in low:
        if "on conflict" not in low:
            return sql.rstrip().rstrip(";") + " ON CONFLICT (email, dimension, value) DO NOTHING"
    if "insert into awing.deleted_accounts" in low or "insert into deleted_accounts" in low:
        if "on conflict" not in low:
            return sql.rstrip().rstrip(";") + " ON CONFLICT (keycloak_sub) DO NOTHING"
    if "insert into awing.data_labels" in low or "insert into data_labels" in low:
        if "on conflict" not in low:
            return sql.rstrip().rstrip(";") + " ON CONFLICT (dim, code) DO NOTHING"
    if "insert into awing.province_aliases" in low or "insert into province_aliases" in low:
        if "on conflict" not in low:
            return sql.rstrip().rstrip(";") + " ON CONFLICT (alias) DO NOTHING"
    if "insert into awing.provinces" in low or "insert into provinces" in low:
        if "on conflict" not in low and "do update" not in low:
            return (
                sql.rstrip().rstrip(";")
                + " ON CONFLICT (province) DO UPDATE SET "
                "level = EXCLUDED.level, venues = EXCLUDED.venues, "
                "region = COALESCE(EXCLUDED.region, provinces.region)"
            )
    if "insert into awing.agg_national_daily" in low or "insert into agg_national_daily" in low:
        if "on conflict" not in low:
            return (
                sql.rstrip().rstrip(";")
                + " ON CONFLICT (date) DO UPDATE SET "
                "connections = EXCLUDED.connections, views = EXCLUDED.views, "
                "venues = EXCLUDED.venues, partners = EXCLUDED.partners, "
                "provinces_covered = EXCLUDED.provinces_covered, source = EXCLUDED.source"
            )
    if "insert into awing.venue_types" in low or "insert into venue_types" in low:
        if "on conflict" not in low:
            return (
                sql.rstrip().rstrip(";")
                + " ON CONFLICT (type) DO UPDATE SET count = EXCLUDED.count"
            )
    if "insert into awing.ad_formats" in low or "insert into ad_formats" in low:
        if "on conflict" not in low:
            return (
                sql.rstrip().rstrip(";")
                + " ON CONFLICT (name) DO UPDATE SET "
                "metric_label = EXCLUDED.metric_label, metric_value = EXCLUDED.metric_value, "
                "duration_seconds = EXCLUDED.duration_seconds, description = EXCLUDED.description"
            )
    if "insert into awing.industry_stats" in low or "insert into industry_stats" in low:
        if "on conflict" not in low:
            return (
                sql.rstrip().rstrip(";")
                + " ON CONFLICT (industry) DO UPDATE SET "
                "engagement = EXCLUDED.engagement, reach = EXCLUDED.reach, "
                "impressions = EXCLUDED.impressions"
            )
    if "insert into awing.newsletter_subscribers" in low or "insert into newsletter_subscribers" in low:
        if "on conflict" not in low:
            return sql.rstrip().rstrip(";") + " ON CONFLICT (email) DO NOTHING"
    return sql