from __future__ import annotations

import unittest

from config.settings import load_settings
from market.models import Candle
from strategies.impulse_simple_v1 import squeeze_episode_at
from strategies.models import SqueezePoint


FOUR_HOURS = 4 * 3_600_000


def _candles(count: int) -> list[Candle]:
    return [Candle(i * FOUR_HOURS, 1, 1, 1, 1, 1, 1) for i in range(count)]


class SqueezeEpisodeTests(unittest.TestCase):
    def test_episode_opens_on_two_of_three_and_keeps_first_start_and_minimum(self) -> None:
        settings = load_settings()
        points = [
            SqueezePoint(0, .04, .50), SqueezePoint(FOUR_HOURS, .03, .14),
            SqueezePoint(2 * FOUR_HOURS, .01, .13), SqueezePoint(3 * FOUR_HOURS, .02, .14),
        ]
        episode = squeeze_episode_at(points, _candles(4), 4 * FOUR_HOURS, settings)
        self.assertIsNotNone(episode)
        self.assertEqual(episode.start_time_ms, FOUR_HOURS)
        self.assertEqual(episode.minimum_bb_width, .01)
        self.assertEqual(episode.minimum_bb_width_time_ms, 2 * FOUR_HOURS)

    def test_new_episode_requires_two_consecutive_reset_bars(self) -> None:
        settings = load_settings()
        points = [
            SqueezePoint(0, .03, .14), SqueezePoint(FOUR_HOURS, .02, .14),
            SqueezePoint(2 * FOUR_HOURS, .03, .50), SqueezePoint(3 * FOUR_HOURS, .04, .45),
            SqueezePoint(4 * FOUR_HOURS, .03, .14), SqueezePoint(5 * FOUR_HOURS, .02, .14),
        ]
        after_reset = squeeze_episode_at(points, _candles(6), 4 * FOUR_HOURS, settings)
        self.assertIsNone(after_reset)
        reopened = squeeze_episode_at(points, _candles(6), 6 * FOUR_HOURS, settings)
        self.assertIsNotNone(reopened)
        self.assertEqual(reopened.start_time_ms, 4 * FOUR_HOURS)
