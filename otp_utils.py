import re

COUNTRY_FLAGS: dict[str, str] = {
    "EGYPT": "🇪🇬",
    "SAUDI": "🇸🇦",
    "UAE": "🇦🇪",
    "EMIRATES": "🇦🇪",
    "MOROCCO": "🇲🇦",
    "ALGERIA": "🇩🇿",
    "TUNISIA": "🇹🇳",
    "LIBYA": "🇱🇾",
    "IRAQ": "🇮🇶",
    "JORDAN": "🇯🇴",
    "LEBANON": "🇱🇧",
    "SYRIA": "🇸🇾",
    "YEMEN": "🇾🇪",
    "PALESTINE": "🇵🇸",
    "SUDAN": "🇸🇩",
    "KUWAIT": "🇰🇼",
    "QATAR": "🇶🇦",
    "OMAN": "🇴🇲",
    "BAHRAIN": "🇧🇭",
    "MOZAMBIQUE": "🇲🇿",
    "USA": "🇺🇸",
    "UNITED STATES": "🇺🇸",
    "AMERICA": "🇺🇸",
    "CANADA": "🇨🇦",
    "UK": "🇬🇧",
    "UNITED KINGDOM": "🇬🇧",
    "BRITAIN": "🇬🇧",
    "ENGLAND": "🇬🇧",
    "FRANCE": "🇫🇷",
    "GERMANY": "🇩🇪",
    "ITALY": "🇮🇹",
    "SPAIN": "🇪🇸",
    "NETHERLANDS": "🇳🇱",
    "POLAND": "🇵🇱",
    "PORTUGAL": "🇵🇹",
    "ROMANIA": "🇷🇴",
    "RUSSIA": "🇷🇺",
    "UKRAINE": "🇺🇦",
    "TURKEY": "🇹🇷",
    "INDIA": "🇮🇳",
    "INDONESIA": "🇮🇩",
    "PAKISTAN": "🇵🇰",
    "BANGLADESH": "🇧🇩",
    "VIETNAM": "🇻🇳",
    "PHILIPPINES": "🇵🇭",
    "MALAYSIA": "🇲🇾",
    "THAILAND": "🇹🇭",
    "CHINA": "🇨🇳",
    "JAPAN": "🇯🇵",
    "KOREA": "🇰🇷",
    "BRAZIL": "🇧🇷",
    "MEXICO": "🇲🇽",
    "ARGENTINA": "🇦🇷",
    "COLOMBIA": "🇨🇴",
    "CHILE": "🇨🇱",
    "PERU": "🇵🇪",
    "NIGERIA": "🇳🇬",
    "KENYA": "🇰🇪",
    "GHANA": "🇬🇭",
    "ETHIOPIA": "🇪🇹",
    "TANZANIA": "🇹🇿",
    "SOUTH AFRICA": "🇿🇦",
    "IVORY": "🇨🇮",
    "COTE": "🇨🇮",
    "CAMEROON": "🇨🇲",
    "SENEGAL": "🇸🇳",
    "ANGOLA": "🇦🇴",
    "MADAGASCAR": "🇲🇬",
    "ZAMBIA": "🇿🇲",
    "ZIMBABWE": "🇿🇼",
    "AUSTRALIA": "🇦🇺",
}


def get_country_flag(range_name: str) -> str:
    upper = (range_name or "").upper()
    for key, flag in COUNTRY_FLAGS.items():
        if key in upper:
            return flag
    return "🌍"


def extract_otp(message: str) -> str | None:
    """Extract common OTP formats like G-482915, 123-456, or 4-8 digit codes."""
    if not message:
        return None

    # Formats like G-482915 or WA-123456
    prefixed = re.search(r"\b[A-Za-z]{1,4}-\d{4,8}\b", message)
    if prefixed:
        return prefixed.group(0)

    # Formats like 123-456
    dashed = re.search(r"\b\d{3}-\d{3}\b", message)
    if dashed:
        return dashed.group(0)

    # Context-aware Arabic/English OTP match (e.g. "code: 12345" or "الرمز 123456")
    contextual = re.search(
        r"(?:code|otp|pin|رمز|كود|تفعيل|تحقق)\s*(?:is|هو|:|-)?\s*(\d{4,8})\b",
        message,
        re.IGNORECASE,
    )
    if contextual:
        return contextual.group(1)

    # Standard 4 to 8 digit codes
    digits = re.search(r"\b\d{4,8}\b", message)
    if digits:
        return digits.group(0)

    return None
