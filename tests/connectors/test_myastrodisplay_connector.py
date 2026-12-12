"""MyAstroDisplay connector: admin settings validation, health and the clamped settings."""

import pytest

from connectors.myastrodisplay_connector import (
    MAX_DEVICES_PER_USER_LIMIT,
    MIN_POLL_INTERVAL_S,
    MyAstroDisplayConnector,
)


class TestValidateConfig:
    def test_defaults_are_valid(self):
        """An empty block falls back to the defaults, which pass."""
        assert MyAstroDisplayConnector.validate_config({}) is None

    def test_poll_interval_below_the_minimum_is_rejected(self):
        """A poll interval under the floor is refused with the floor in the message."""
        error = MyAstroDisplayConnector.validate_config({'poll_interval_s': MIN_POLL_INTERVAL_S - 1})
        assert error == f'poll_interval_s must be at least {MIN_POLL_INTERVAL_S}'

    @pytest.mark.parametrize('devices', [0, MAX_DEVICES_PER_USER_LIMIT + 1])
    def test_device_cap_out_of_bounds_is_rejected(self, devices):
        """The per-user device cap must stay between 1 and the hard limit."""
        error = MyAstroDisplayConnector.validate_config({'max_devices_per_user': devices})
        assert error == f'max_devices_per_user must be between 1 and {MAX_DEVICES_PER_USER_LIMIT}'


class TestStatus:
    def test_configured_and_reachable_without_external_service(self):
        """Nothing external to reach: the connector is usable and healthy as soon as it exists."""
        connector = MyAstroDisplayConnector({})
        assert connector.is_configured() is True
        assert connector.health_check() == {'reachable': True, 'modules': {}}


class TestSettings:
    def test_defaults(self):
        """Off by default, 3 screens per user, a poll every 5 minutes."""
        connector = MyAstroDisplayConnector({})
        assert connector.is_enabled() is False
        assert connector.settings() == {'poll_interval_s': 300, 'max_devices_per_user': 3}

    def test_enabled_by_the_admin(self):
        """The admin's switch turns the connector on."""
        assert MyAstroDisplayConnector({'enabled': True}).is_enabled() is True

    def test_saved_values_are_used_and_unknown_keys_ignored(self):
        """Saved values override the defaults; keys outside CONFIG_FIELDS are dropped."""
        connector = MyAstroDisplayConnector({'poll_interval_s': 120, 'max_devices_per_user': 5, 'other': 1})
        assert connector.settings() == {'poll_interval_s': 120, 'max_devices_per_user': 5}

    def test_values_are_clamped_to_their_bounds(self):
        """A too-short interval and an out-of-range cap are pulled back inside their bounds."""
        assert MyAstroDisplayConnector({'poll_interval_s': 5, 'max_devices_per_user': 99}).settings() == {
            'poll_interval_s': MIN_POLL_INTERVAL_S,
            'max_devices_per_user': MAX_DEVICES_PER_USER_LIMIT,
        }
        assert MyAstroDisplayConnector({'max_devices_per_user': -4}).settings()['max_devices_per_user'] == 1

    @pytest.mark.parametrize('bad', ['soon', None, [1]])
    def test_unparseable_values_fall_back_to_the_defaults(self, bad):
        """A saved value that is not a number is replaced by its default instead of failing."""
        connector = MyAstroDisplayConnector({'poll_interval_s': bad, 'max_devices_per_user': bad})
        assert connector.settings() == {'poll_interval_s': 300, 'max_devices_per_user': 3}
