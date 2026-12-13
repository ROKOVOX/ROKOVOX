"""Provider subscription validation and shared local request limits."""
from __future__ import annotations

import math
import threading

import httpx

from .elevenlabs_route import http_route


API = "https://api.elevenlabs.io"
MAX_TTS_REQUEST_CHARS = 1000


class CreditLimitError(RuntimeError):
    """Expected local refusal before submitting any input to the provider."""


def checked_account(data: dict, confirmations: dict) -> dict:
    tier = data.get("tier")
    flags = {"free": "ELEVENLABS_FREE_ONLY_CONFIRMED",
             "creator": "ELEVENLABS_CREATOR_CONFIRMED"}
    if tier not in flags or data.get("status") not in ("free", "active"):
        raise RuntimeError("Unsupported ElevenLabs account tier/status; allowed tiers: free, creator")
    flag = flags[tier]
    if confirmations.get(flag, "").lower() != "true":
        raise RuntimeError(f"ElevenLabs {tier} requires {flag}=true")
    if data.get("can_extend_character_limit") or data.get("allowed_to_extend_character_limit"):
        raise RuntimeError("Account overage is enabled; refusing live TTS")
    limit, count = data.get("character_limit"), data.get("character_count")
    if type(limit) is not int or type(count) is not int or not 0 <= count <= limit:
        raise RuntimeError("Invalid ElevenLabs character balance")
    return {"tier": tier, "status": data["status"], "remaining": limit-count,
            "overage_enabled": False}


class FreeBudget:
    def __init__(self, key: str, confirmations: dict, startup_stage=None, reserve_floor=None, proxy=None,
                 verified_account=None):
        self.key = key
        if verified_account is None:
            if startup_stage:
                startup_stage("startup/account-client-init")
            with httpx.Client(base_url=API, headers={"xi-api-key": key}, timeout=20, **http_route(proxy)) as client:
                if startup_stage:
                    startup_stage("startup/account-request")
                response = client.get("/v1/user/subscription")
                response.raise_for_status()
                data = response.json()
            if startup_stage:
                startup_stage("startup/account-validation")
            verified_account = checked_account(data, confirmations)
        account = verified_account
        self.account = account
        self.tier = account["tier"]
        self.verified_remaining = self.left = account["remaining"]
        if reserve_floor is not None and (type(reserve_floor) is not int or reserve_floor<0 or self.tier!='creator'):
            raise RuntimeError('Invalid Creator credit reserve')
        minimum=1500 if reserve_floor is None else reserve_floor
        if self.left == 0:
            raise CreditLimitError('verified_credit_exhausted')
        if self.left < minimum:
            raise CreditLimitError('verified_credit_reserve')
        self.used = 0
        self.lock = threading.Lock()

    def configure_creator_session(self, *, max_chars, reserve, credit_units_per_char):
        """Explicit bounded test-session planning; ordinary guards unchanged.

        Reservation units are conservative local accounting, not measured debit.
        """
        if (self.tier!='creator' or type(max_chars) is not int or not 1<=max_chars<=10000
                or type(reserve) is not int or reserve<0
                or type(credit_units_per_char) is not int or credit_units_per_char<1
                or self.used or self.left<reserve+max_chars*credit_units_per_char):
            raise RuntimeError('Creator test budget configuration rejected')
        self.session_max_chars=max_chars
        self.reserve_floor=reserve
        self.credit_units_per_char=credit_units_per_char

    def claim(self, text: str) -> None:
        with self.lock:
            if len(text) > MAX_TTS_REQUEST_CHARS:
                raise CreditLimitError('tts_request_too_long')
            units=math.ceil(len(text)*getattr(self,'credit_units_per_char',1))
            maximum=getattr(self,'session_max_chars',2000)
            if maximum is not None and self.used + len(text) > maximum:
                raise CreditLimitError('session_character_cap')
            floor = getattr(self, 'reserve_floor', 500)
            if self.left - units < floor:
                verified = getattr(self, 'verified_remaining', self.left)
                raise CreditLimitError('verified_credit_reserve' if verified - units < floor
                                       else 'estimated_credit_reserve')
            self.left -= units
            self.used += len(text)

    def refund_unsubmitted(self, characters: int) -> int:
        """Reverse a proven unsubmitted reservation; caller owns its attempt fence."""
        with self.lock:
            units=characters*getattr(self,'credit_units_per_char',1)
            self.used -= characters
            self.left += units
            return units

    def configure_creator_reserve(self, *, reserve, credit_units_per_char):
        """Explicit continuous Creator test mode: reserve, no session character cap."""
        if (self.tier!='creator' or type(reserve) is not int or reserve<0
                or type(credit_units_per_char) is not int or credit_units_per_char<1
                or self.used or self.left<reserve):
            raise RuntimeError('Creator reserve configuration rejected')
        self.session_max_chars=None
        self.reserve_floor=reserve
        self.credit_units_per_char=credit_units_per_char


def account_state(client: httpx.Client, confirmations: dict, startup_stage=None) -> dict:
    if startup_stage:
        startup_stage("startup/account-request")
    response = client.get("/v1/user/subscription")
    response.raise_for_status()
    data = response.json()
    if startup_stage:
        startup_stage("startup/account-validation")
    return checked_account(data, confirmations)
