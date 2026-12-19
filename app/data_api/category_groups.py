"""Nhóm địa điểm theo Figma Website 2.0 -> business_category thô của ACM (service call)."""

# Thứ tự = thứ tự pill trên Figma: Cà phê & nhà hàng, Siêu thị, Cửa hàng
# tiện lợi, TTTM & giải trí, Y tế, Giao thông.
CATEGORY_GROUPS: dict[str, dict] = {
    "cafe-restaurant": {
        "label": "Cà phê & nhà hàng",
        "categories": [
            "Coffee - Beverage Chains",
            "Restaurant",
            "Coffee - Beverage Chains, Restaurant",
        ],
    },
    "supermarket": {
        "label": "Siêu thị",
        "categories": ["Supermarket/Mart"],
    },
    "convenience": {
        "label": "Cửa hàng tiện lợi",
        "categories": ["Convenience Store"],
    },
    "mall-entertainment": {
        "label": "TTTM & giải trí",
        "categories": ["Mall", "Cinema", "Entertainment Venue", "Event Venues"],
    },
    "healthcare": {
        "label": "Y tế",
        "categories": ["Hospital"],
    },
    "transport": {
        "label": "Giao thông",
        "categories": ["Public Transportation", "Airport", "Service Area"],
    },
}

# Category thô đã biết từ ACM nhưng không thuộc 6 nhóm Figma: vẫn lọc
# trực tiếp được qua category=<tên thô> như trước.
RAW_CATEGORIES = frozenset(
    {
        "Airport", "Apartment", "Campus", "Cinema",
        "Coffee - Beverage Chains", "Coffee - Beverage Chains, Restaurant",
        "Convenience Store", "Entertainment Venue", "Event Venues",
        "Fitness Center", "Hospital", "Mall", "Public Transportation",
        "Resort/Hotel", "Restaurant", "Retail Store", "Service Area",
        "Showroom", "Spa/Beauty Center", "Supermarket/Mart",
    }
)

# Mọi business_category thô thuộc 6 nhóm Figma (đếm total partners/top, service call).
ALL_GROUP_CATEGORIES: list[str] = list(
    dict.fromkeys(
        cat for g in CATEGORY_GROUPS.values() for cat in g["categories"]
    )
)

_BY_LABEL = {g["label"].casefold(): code for code, g in CATEGORY_GROUPS.items()}


def resolve_category_group(value: str | None) -> str | None:
    """Mã nhóm Figma từ code hoặc nhãn tiếng Việt, None nếu không khớp (service call)."""
    if not value:
        return None
    raw = str(value).strip()
    if raw in CATEGORY_GROUPS:
        return raw
    return _BY_LABEL.get(raw.casefold())


def expand_category(value: str | None) -> list[str] | None:
    """category param -> danh sách business_category thô để lọc IN (service call)."""
    if not value:
        return None
    code = resolve_category_group(value)
    if code is not None:
        return list(CATEGORY_GROUPS[code]["categories"])
    return [str(value).strip()]
