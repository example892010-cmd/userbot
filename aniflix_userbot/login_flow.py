from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class LoginState:
    """Transient state for the owner-only Telegram phone/OTP/2FA wizard."""

    stage: str = "idle"  # idle | phone | code | password
    phone: str | None = None
    phone_code_hash: str | None = None

    def reset(self) -> None:
        self.stage = "idle"
        self.phone = None
        self.phone_code_hash = None


def normalize_phone(value: str) -> str:
    phone = re.sub(r"[\s().-]", "", value.strip())
    if phone.startswith("00"):
        phone = "+" + phone[2:]
    if not phone.startswith("+"):
        raise ValueError("Include the country code, for example +919876543210.")
    digits = phone[1:]
    if not digits.isdigit() or not 7 <= len(digits) <= 15:
        raise ValueError("That phone number does not look valid. Include the country code.")
    return phone


def normalize_code(value: str) -> str:
    code = re.sub(r"[\s-]", "", value.strip())
    if not code.isdigit() or not 4 <= len(code) <= 8:
        raise ValueError("Enter the numeric Telegram login code exactly as received.")
    return code
