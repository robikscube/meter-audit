"""Advisory, non-PII jurisdiction profile routing hint contracts (v2.7.1).

Strictly region-level metadata only:
- `country` is limited to 'CA', 'US', or 'UNKNOWN'.
- `region` is limited to a 2-letter ISO 3166-2 province/state code (e.g. 'ON', 'QC', 'NS', 'CA');
  street addresses, postal codes, account numbers, and client names are rejected.
- Advisory only: `modules/mv_engine/` never silently overrides an explicit `program_profile`.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, StrictBool, model_validator

from contracts.base import ContractModel, ProgramProfileId

JurisdictionCountry = Literal["CA", "US", "UNKNOWN"]
JurisdictionHintSource = Literal["weather_station", "utility_header", "user_input", "none"]


def _validate_region_code(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("region must be a 2-letter ISO 3166-2 province/state code string or None.")
    code = value.strip().upper()
    if len(code) != 2 or not code.isascii() or not code.isalpha():
        raise ValueError(
            "region must be a 2-letter uppercase ISO 3166-2 province/state code "
            "(e.g. 'ON', 'QC', 'NS', 'CA'); postal codes and street addresses are forbidden."
        )
    return code


RegionCode = Annotated[
    str,
    BeforeValidator(_validate_region_code),
    Field(min_length=2, max_length=2, pattern=r"^[A-Z]{2}$"),
]


class JurisdictionProfileHint(ContractModel):
    """Advisory, non-PII regional hint helping desktop AI agents suggest a program profile."""

    country: JurisdictionCountry = "UNKNOWN"
    region: RegionCode | None = None
    source: JurisdictionHintSource = "none"
    suggested_profiles: tuple[ProgramProfileId, ...] = ()
    fallback_profile: ProgramProfileId = "ashrae_14_2023"
    requires_user_confirmation: StrictBool = True

    @model_validator(mode="after")
    def _validate_hint(self) -> JurisdictionProfileHint:
        if self.country == "UNKNOWN":
            if self.region is not None:
                raise ValueError("region must be None when country is 'UNKNOWN'.")
            if self.suggested_profiles:
                raise ValueError("suggested_profiles must be empty when country is 'UNKNOWN'.")
        if len(set(self.suggested_profiles)) != len(self.suggested_profiles):
            raise ValueError("suggested_profiles must not contain duplicate profile IDs.")
        return self
