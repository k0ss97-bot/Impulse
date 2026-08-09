from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from ignition.orchestrator import due_frames
from ignition.outbox import retry_delay_ms
from ignition.repository import IgnitionRepository
from market.adapters import ExchangeInstrument, _PublicHttp, crypto_only


class IgnitionInfrastructureTests(unittest.TestCase):
    def test_shared_boundary_waits_and_orders_senior_first(self) -> None:
        delays={"4h":90,"15m":30,"5m":20}
        boundary=240*60_000
        self.assertEqual(due_frames(boundary+20_000,delays),())
        self.assertEqual(due_frames(boundary+90_000,delays),("4h","15m","5m"))
        regular_15=255*60_000
        self.assertEqual(due_frames(regular_15+20_000,delays),())
        self.assertEqual(due_frames(regular_15+30_000,delays),("15m","5m"))

    def test_cursor_never_moves_backwards(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo=IgnitionRepository(Path(directory)/"state.db")
            repo.set_cursor("bybit","BTCUSDT","5m",100)
            repo.set_cursor("bybit","BTCUSDT","5m",50)
            self.assertEqual(repo.get_cursor("bybit","BTCUSDT","5m"),100)

    def test_universe_excludes_non_crypto_stable_and_inactive(self) -> None:
        rows=[
            ExchangeInstrument("bybit","BTCUSDT","BTCUSDT",True,"USDT"),
            ExchangeInstrument("bybit","TSLAUSDT","TSLAUSDT",True,"USDT"),
            ExchangeInstrument("bybit","USDCUSDT","USDCUSDT",True,"USDT"),
            ExchangeInstrument("bybit","ETHBTCUSDT","ETHBTCUSDT",True,"USDT"),
            ExchangeInstrument("bybit","ETHUSDT","ETHUSDT",False,"USDT"),
        ]
        self.assertEqual([x.normalized_symbol for x in crypto_only(rows)],["BTCUSDT"])

    def test_telegram_error_backoff_distinguishes_auth_and_rate_limit(self) -> None:
        self.assertEqual(retry_delay_ms(401,1),24*60*60_000)
        self.assertEqual(retry_delay_ms(403,1),24*60*60_000)
        self.assertGreater(retry_delay_ms(429,3),retry_delay_ms(None,1))

    def test_public_api_retries_http_error(self) -> None:
        http=_PublicHttp("https://example.invalid",max_retries=1,min_interval=0)
        error=HTTPError("x",429,"rate",{},None)
        with patch("market.adapters.urlopen",side_effect=error), patch("market.adapters.time.sleep"):
            with self.assertRaises(RuntimeError): http.get("/x",{})
        self.assertEqual(http.retries,1); self.assertEqual(http.errors,2)


if __name__=="__main__": unittest.main()
