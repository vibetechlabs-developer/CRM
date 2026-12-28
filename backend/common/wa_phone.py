import re


def last_ten(value):
    digits = re.sub(r"[^0-9]", "", str(value or ""))
    return digits[-10:] if len(digits) >= 10 else ""


def wa_phone(value):
    digits = last_ten(value)
    return "+1" + digits if digits else None


def link_phone(value):
    text = str(value or "").strip()
    if not re.fullmatch(r"(?:\+?1)?[0-9]{10}", text):
        return None
    return last_ten(text)
