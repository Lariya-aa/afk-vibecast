#!/usr/bin/env python3

from __future__ import annotations

import unittest

from device_profiles import hardware_aliases, profile_for


class DeviceProfileTests(unittest.TestCase):
    def test_first_generation_aliases_share_one_profile(self) -> None:
        self.assertEqual(profile_for("MDZ-25-DA"), profile_for("S12A"))
        self.assertIn("S12", hardware_aliases("MDZ-25-DA"))

    def test_known_command_limited_device_is_explicit(self) -> None:
        self.assertFalse(profile_for("LX04").command_tts)


if __name__ == "__main__":
    unittest.main()
