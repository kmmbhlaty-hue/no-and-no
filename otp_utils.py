import re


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

    # Standard 4 to 8 digit codes
    digits = re.search(r"\b\d{4,8}\b", message)
    if digits:
        return digits.group(0)

    return None
