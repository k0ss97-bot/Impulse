from __future__ import annotations

from market.models import Instrument


def eligible_symbols(instruments: list[Instrument], excluded_symbols: tuple[str, ...]) -> list[str]:
    excluded = set(excluded_symbols)
    return sorted(
        instrument.symbol
        for instrument in instruments
        if instrument.status == "Trading"
        and instrument.quote_coin == "USDT"
        and instrument.contract_type in {"LinearPerpetual", ""}
        and instrument.symbol.endswith("USDT")
        and instrument.symbol not in excluded
    )
