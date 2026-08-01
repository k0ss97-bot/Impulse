from __future__ import annotations

from market.models import Instrument


TOKENIZED_STOCKS_ETFS_INDICES_METALS_FX_AND_STABLES = {
    "AALUSDT", "AAOIUSDT", "AAPLUSDT", "ADBEUSDT", "AEHRUSDT", "ALABUSDT", "AMATUSDT",
    "AMCUSDT", "AMDSTOCKUSDT", "AMZNUSDT", "APLDUSDT", "APPSTOCKUSDT", "ARKKUSDT",
    "ARMUSDT", "ASMLUSDT", "ASTSUSDT", "AVGOUSDT", "AXTIUSDT", "BABAUSDT", "BILLUSDT",
    "BITOUSDT", "BMNRUSDT", "BRKBUSDT", "CATSTOCKUSDT", "CIENUSDT", "COHRUSDT",
    "COINUSDT", "COSTUSDT", "CRCLUSDT", "CRDOUSDT", "CRMUSDT", "CRWDUSDT", "CRWVUSDT",
    "CSCOUSDT", "CXMTUSDT", "DELLUSDT", "DKNGUSDT", "DRAMUSDT", "EWJUSDT", "EWYUSDT",
    "FLNCUSDT", "FWDIUSDT", "GDXUSDT", "GEVUSDT", "GIGADEVICEUSDT", "GLWUSDT",
    "GMESTOCKUSDT", "GOOGLUSDT", "GPSUSDT", "GSUSDT", "HIMSUSDT", "HPEUSDT",
    "HYUNDAIUSDT", "IBMUSDT", "INTCUSDT", "INTWUSDT", "IONQUSDT", "IRENUSDT",
    "IWMUSDT", "KLACUSDT", "KORUUSDT", "LLYUSDT", "LRCXUSDT", "MARAUSDT", "METAUSDT",
    "MRVLUSDT", "MSFTUSDT", "MSTRUSDT", "MUUSDT", "MUUUSDT", "NBISUSDT", "NFLXUSDT",
    "NOKIAUSDT", "NVDLUSDT", "NVDAUSDT", "ORCLUSDT", "PANWUSDT", "PENGSTOCKUSDT",
    "PLTRUSDT", "POETUSDT", "POPMARTUSDT", "QCOMUSDT", "QQQUSDT", "RDWUSDT",
    "RIVNUSDT", "RKLBUSDT", "SAMSUNGUSDT", "SKHYNIXUSDT", "SKHYUSDT", "SMCIUSDT",
    "SMHUSDT", "SNDKUSDT", "SNOWUSDT", "SOFIUSDT", "SONYUSDT", "SOXLUSDT",
    "SOXSUSDT", "SOXXUSDT", "SPYUSDT", "SQQQUSDT", "TBTUSDT", "TENCENTUSDT",
    "TMFUSDT", "TQQQUSDT", "TSLAUSDT", "TSLLUSDT", "TSMUSDT", "TTWOUSDT", "TXNUSDT",
    "TZAUSDT", "UVXYUSDT", "VRTUSDT", "WDCUSDT", "WENSTOCKUSDT", "WMTUSDT",
    "XBIUSDT", "XLEUSDT", "XLFUSDT", "XLKUSDT", "XLVUSDT", "ZMUSDT",
    "PAXGUSDT", "XAGUSDT", "XAUTUSDT", "XAUUSDT",
    "DAIUSDT", "FDUSDUSDT", "RLUSDUSDT", "STABLEUSDT", "STBLUSDT", "TUSDUSDT",
    "USDCUSDT", "USDDUSDT", "USDEUSDT", "USD1USDT", "USTCUSDT",
    "ETHBTCUSDT",
}


def exclusion_reason(symbol: str) -> str | None:
    if symbol in TOKENIZED_STOCKS_ETFS_INDICES_METALS_FX_AND_STABLES:
        return "non_crypto_or_stable_or_synthetic"
    if symbol.endswith("STOCKUSDT"):
        return "tokenized_stock"
    return None


def is_real_crypto_usdt_perpetual_symbol(symbol: str) -> bool:
    return symbol.endswith("USDT") and exclusion_reason(symbol) is None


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
        # Bybit explicitly classifies tokenized equities/ETFs/indices as
        # "stock" and metals as "commodity". Empty and "innovation" are the
        # crypto perpetual classes currently returned by the public API.
        and instrument.symbol_type.lower() in {"", "innovation"}
        and is_real_crypto_usdt_perpetual_symbol(instrument.symbol)
    )
