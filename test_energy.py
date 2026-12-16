"""Energy estimates, calendar boundaries and cache behavior."""

import datetime as dt
import os
import time
import unittest
from unittest.mock import patch

from solarview.energy import integrate, midnight


class EnergyTests(unittest.TestCase):
    """Check the conversion from point samples to accumulated kWh."""

    def test_constant_power(self) -> None:
        """One hour at 1 kW produces 1 kWh regardless of the polling interval."""
        rows = [(ts, 1000) for ts in range(0, 3601, 5)]
        self.assertEqual(integrate(rows, 0, 3600), (1.0, 3600))

    def test_gaps_and_zero(self) -> None:
        """Count observed zero power and omit long outages."""
        rows = [(0, 0), (5, 0), (21, 1000), (31, 3000)]
        self.assertEqual(integrate(rows, 0, 31), (20000 / 3600000, 15))
        self.assertEqual(integrate([(5, 1000)], 0, 10), (0, 0))

    def test_midnight(self) -> None:
        """Split a ramp across midnight without losing or double counting energy."""
        rows = [(95, 0), (105, 2000)]
        self.assertEqual(integrate(rows, 0, 100), (2500 / 3600000, 5))
        self.assertEqual(integrate(rows, 100, 200), (7500 / 3600000, 5))

    def test_dst(self) -> None:
        """Use the actual durations of Madrid's spring and autumn clock changes."""
        self.addCleanup(time.tzset)
        self.enterContext(patch.dict(os.environ, TZ="Europe/Madrid"))
        time.tzset()
        for month, day, hours in [(3, 29, 23), (10, 25, 25)]:
            date = dt.date(2026, month, day)
            self.assertEqual(midnight(date + dt.timedelta(days=1)) - midnight(date), hours * 3600)
