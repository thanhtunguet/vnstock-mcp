"""Lỗi nghiệp vụ với mã ổn định cho MCP tools."""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    code = "INTERNAL_ERROR"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class UnknownSymbol(DomainError):
    code = "UNKNOWN_SYMBOL"


class AmbiguousSymbol(DomainError):
    code = "AMBIGUOUS_SYMBOL"


class UnsupportedInstrument(DomainError):
    code = "UNSUPPORTED_INSTRUMENT"


class RangeTooLarge(DomainError):
    code = "RANGE_TOO_LARGE"


class InvalidRange(DomainError):
    code = "INVALID_RANGE"


class InvalidInput(DomainError):
    code = "INVALID_INPUT"


class NoPriceData(DomainError):
    code = "NO_PRICE_DATA"


class SsiUnavailable(DomainError):
    code = "SSI_UNAVAILABLE"


class SourceUnavailable(DomainError):
    code = "SOURCE_UNAVAILABLE"

    def __init__(self, message: str, *, source: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message, details={**(details or {}), "source": source})


class UnsupportedMarket(DomainError):
    code = "UNSUPPORTED_MARKET"


class UnsupportedInterval(DomainError):
    code = "UNSUPPORTED_INTERVAL"


class CatalogUnavailable(DomainError):
    code = "CATALOG_UNAVAILABLE"
