"""Test suite for the settings schema."""

import datetime
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError
from ruamel.yaml import YAML

from config import get_settings_metadata
from config._schema import LogLevel, SettingsSchema

from .conftest import (
    DEFAULT_EASTER_EGG_PROBABILITY,
    MINIMAL_CONFIG,
    VALID_BOT_TOKEN,
    VALID_MAIN_GUILD_ID,
    VALID_WEBHOOK_URL,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path
    from typing import Final

    from config import ConfigSettingMetadata

__all__: Sequence[str] = ()


REQUIRED_SETTINGS: Final[Mapping[str, object]] = {
    "discord": {"bot-token": VALID_BOT_TOKEN, "main-guild-id": VALID_MAIN_GUILD_ID}
}

LINK_SETTING_NAMES: Final[Sequence[str]] = (
    "purchase-membership",
    "membership-perks",
    "moderation-policy",
    "custom-discord-invite-link",
)


def _config(**overrides: object) -> Mapping[str, object]:  # noqa: CAR150
    """Build a valid raw configuration, with the given top-level sections replaced."""
    return {**REQUIRED_SETTINGS, **overrides}


class TestRequiredSettings:
    """Test case for which settings a configuration must provide."""

    @staticmethod
    def test_minimal_configuration_is_valid() -> None:
        """Test that a configuration holding only the required settings validates."""
        settings: SettingsSchema = SettingsSchema.model_validate(_config())

        assert settings.discord.main_guild_id == VALID_MAIN_GUILD_ID

    @staticmethod
    @pytest.mark.parametrize("missing_section", ("discord",))
    def test_missing_required_section_is_rejected(missing_section: str) -> None:
        """Test that omitting a required section is rejected."""
        raw_settings: dict[str, object] = dict(REQUIRED_SETTINGS)
        del raw_settings[missing_section]

        with pytest.raises(ValidationError, match="Field required"):
            SettingsSchema.model_validate(raw_settings)

    @staticmethod
    def test_unknown_setting_is_rejected() -> None:
        """Test that a setting the schema does not declare is rejected."""
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            SettingsSchema.model_validate(_config(**{"not-a-real-setting": True}))

    @staticmethod
    def test_setting_written_with_underscores_is_rejected() -> None:
        """
        Test that a setting written with underscores, rather than hyphens, is rejected.

        Every "/config" command finds a setting by its hyphenated name, so a setting
        written with underscores could be loaded, but never viewed or changed from Discord.
        """
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            SettingsSchema.model_validate(
                _config(commands={"ping": {"easter_egg_probability": 0.5}})
            )

    @staticmethod
    def test_every_optional_section_may_be_omitted() -> None:
        """Test that omitting every optional section still produces usable defaults."""
        settings: SettingsSchema = SettingsSchema.model_validate(_config())

        assert settings.logging.console.log_level == LogLevel.INFO
        assert settings.commands.ping.easter_egg_probability == DEFAULT_EASTER_EGG_PROBABILITY
        assert settings.reminders.send_get_roles_reminders.enabled is True
        assert settings.auto_add_committee_to_threads is True
        assert settings.community_group.links.purchase_membership is None
        assert settings.community_group.msl.organisation_id is None

    @staticmethod
    def test_discord_log_channel_section_is_optional() -> None:
        """
        Test that the Discord log-channel section may be omitted from within `logging`.

        This section holds a required webhook URL, so it must be possible to configure
        other logging destinations without providing one.
        """
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(logging={"console": {"log-level": "DEBUG"}})
        )

        assert settings.logging.discord_channel is None
        assert settings.logging.console.log_level == LogLevel.DEBUG

    @staticmethod
    def test_discord_log_channel_requires_a_webhook_url() -> None:
        """Test that providing the Discord log-channel section requires a webhook URL."""
        with pytest.raises(ValidationError, match="Field required"):
            SettingsSchema.model_validate(
                _config(logging={"discord-channel": {"log-level": "ERROR"}})
            )


class TestDurationParsing:
    """Test case for parsing the delay/interval strings used by time-based settings."""

    @staticmethod
    @pytest.mark.parametrize(
        ("raw_duration", "expected_duration"),
        (
            ("30s", datetime.timedelta(seconds=30)),
            ("10m", datetime.timedelta(minutes=10)),
            ("24h", datetime.timedelta(hours=24)),
            ("2d", datetime.timedelta(days=2)),
            ("1h30m", datetime.timedelta(hours=1, minutes=30)),
            ("90m", datetime.timedelta(minutes=90)),
            ("1d12h30m15s", datetime.timedelta(days=1, hours=12, minutes=30, seconds=15)),
            ("0.5h", datetime.timedelta(minutes=30)),
            ("2w", datetime.timedelta(weeks=2)),
            ("1w2d", datetime.timedelta(weeks=1, days=2)),
            ("1H30M", datetime.timedelta(hours=1, minutes=30)),  # NOTE: Capital letters
            ("1h 30m", datetime.timedelta(hours=1, minutes=30)),  # NOTE: Spaces
        ),
    )
    def test_valid_durations_are_parsed(
        raw_duration: str, expected_duration: datetime.timedelta
    ) -> None:
        """Test that a duration written largest-unit-first is parsed."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(commands={"strike": {"timeout-duration": raw_duration}})
        )

        assert settings.commands.strike.timeout_duration == expected_duration

    @staticmethod
    @pytest.mark.parametrize(
        "raw_duration",
        (
            "30m1h",  # NOTE: Units given smallest-first
            "2d1w",  # NOTE: Weeks given after days
            "",  # NOTE: An empty string is not a duration
            "PT1H30M",  # NOTE: An ISO-8601 duration
            "01:30:00",
            "5",  # NOTE: No unit given
            "5x",  # NOTE: An unknown unit
            "-1h",
        ),
    )
    def test_invalid_durations_are_rejected(raw_duration: str) -> None:
        """Test that anything outside the documented duration format is rejected."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(commands={"strike": {"timeout-duration": raw_duration}})
            )

    @staticmethod
    @pytest.mark.parametrize(
        "raw_duration",
        (
            "9999999999w",
            "999999999d24h",  # NOTE: Each part fits, but their total does not
            f"{'9' * 400}s",  # NOTE: So many digits that it is read as infinity
        ),
    )
    def test_too_long_durations_are_rejected(raw_duration: str) -> None:
        """
        Test that a duration too long to be held as a length of time is rejected.

        A setting with no upper limit of its own is used, so that the rejection can only
        come from the duration parser itself.
        """
        with pytest.raises(ValidationError, match="short enough to be held"):
            SettingsSchema.model_validate(
                _config(reminders={"send-introduction-reminders": {"delay": raw_duration}})
            )

    @staticmethod
    def test_an_already_parsed_duration_is_kept() -> None:
        """
        Test that a value that is already a length of time is accepted unchanged.

        Each default value is re-validated whenever the model holding it is rebuilt, so
        rejecting anything that is not a string would reject the schema's own defaults.
        """
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(commands={"strike": {"timeout-duration": datetime.timedelta(hours=3)}})
        )

        assert settings.commands.strike.timeout_duration == datetime.timedelta(hours=3)


class TestZeroLengthDurations:
    """Test case for durations of no length at all."""

    @staticmethod
    @pytest.mark.parametrize("raw_duration", ("0s", "0m", "0d0h0m0s", "0.0s"))
    def test_a_zero_length_interval_is_rejected(raw_duration: str) -> None:
        """
        Test that an interval of no length at all is rejected.

        Each interval becomes the loop period of a recurring task, so a zero-length one
        would cause that task to run continuously without ever pausing. Rejecting only
        the empty string is not enough, because `0s` is written deliberately.
        """
        with pytest.raises(ValidationError, match="longer than 3 seconds"):
            SettingsSchema.model_validate(
                _config(reminders={"send-get-roles-reminders": {"interval": raw_duration}})
            )

    @staticmethod
    @pytest.mark.parametrize(
        "raw_settings",
        (
            {
                "community-group": {
                    "links": {},
                    "msl": {"auto-cookie-checking": {"interval": "3s"}},
                }
            },
            {"reminders": {"send-introduction-reminders": {"interval": "3s"}}},
            {"reminders": {"send-get-roles-reminders": {"interval": "3s"}}},
        ),
    )
    def test_every_task_interval_must_be_longer_than_3_seconds(
        raw_settings: Mapping[str, object],
    ) -> None:
        """Test that no recurring task can be configured to repeat every 3 seconds or less."""
        with pytest.raises(ValidationError, match="longer than 3 seconds"):
            SettingsSchema.model_validate({**REQUIRED_SETTINGS, **raw_settings})

    @staticmethod
    def test_a_zero_length_delay_is_accepted() -> None:
        """
        Test that waiting no time at all before sending a reminder is allowed.

        Unlike an interval, a delay of zero is a meaningful instruction: send the
        reminder as soon as the member becomes eligible for it.
        """
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(reminders={"send-get-roles-reminders": {"delay": "0s"}})
        )

        assert settings.reminders.send_get_roles_reminders.delay == datetime.timedelta(0)

    @staticmethod
    def test_a_zero_length_strike_timeout_is_rejected() -> None:
        """
        Test that timing a user out for no time at all is rejected.

        The duration is handed straight to Discord when the first strike is applied, so
        a zero-length one would silently apply no moderation action whatsoever.
        """
        with pytest.raises(ValidationError, match="longer than zero"):
            SettingsSchema.model_validate(
                _config(commands={"strike": {"timeout-duration": "0s"}})
            )


class TestDiscordTimeoutLimit:
    """Test case for the longest moderation timeout that Discord will apply."""

    @staticmethod
    @pytest.mark.parametrize(
        ("raw_duration", "expected_duration"),
        (
            ("1s", datetime.timedelta(seconds=1)),
            ("28d", datetime.timedelta(days=28)),
            ("27d23h59m59s", datetime.timedelta(days=27, hours=23, minutes=59, seconds=59)),
        ),
    )
    def test_a_duration_within_the_limit_is_accepted(
        raw_duration: str, expected_duration: datetime.timedelta
    ) -> None:
        """Test that a timeout of 28 days or shorter is accepted, the limit included."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(commands={"strike": {"timeout-duration": raw_duration}})
        )

        assert settings.commands.strike.timeout_duration == expected_duration

    @staticmethod
    @pytest.mark.parametrize("raw_duration", ("28d0h0m1s", "29d", "365d"))
    def test_a_duration_beyond_the_limit_is_rejected(raw_duration: str) -> None:
        """
        Test that a timeout longer than 28 days is rejected.

        Discord refuses to disable a member's communication more than 28 days into the
        future, & Pycord sends the request without checking, so a duration caught here
        would otherwise fail only once a committee-member tried to apply a strike.
        """
        with pytest.raises(ValidationError, match="no longer than 28 days"):
            SettingsSchema.model_validate(
                _config(commands={"strike": {"timeout-duration": raw_duration}})
            )


class TestValueConstraints:
    """Test case for the constraints applied to individual settings values."""

    @staticmethod
    @pytest.mark.parametrize("probability", (0, 0.5, 1))
    def test_easter_egg_probability_accepts_its_range(probability: float) -> None:
        """Test that a probability within zero to one inclusive is accepted."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(commands={"ping": {"easter-egg-probability": probability}})
        )

        assert settings.commands.ping.easter_egg_probability == probability

    @staticmethod
    @pytest.mark.parametrize("probability", (-0.1, 1.1, 100))
    def test_easter_egg_probability_rejects_values_outside_its_range(
        probability: float,
    ) -> None:
        """Test that a probability outside zero to one inclusive is rejected."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(commands={"ping": {"easter-egg-probability": probability}})
            )

    @staticmethod
    @pytest.mark.parametrize(
        "full_name",
        ("Computer Science Society", "St. John's Chess & Go Club", "Society #1: Hello!"),
    )
    def test_group_full_name_accepts_plain_names(full_name: str) -> None:
        """Test that a group name of letters, numbers & simple punctuation is accepted."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(**{"community-group": {"full-name": full_name}})
        )

        assert settings.community_group.full_name == full_name

    @staticmethod
    @pytest.mark.parametrize(
        "full_name",
        ("@everyone", "<@&1234567890123456789>", "**Bold** Society", "Société", "A" * 51),
    )
    def test_group_full_name_rejects_mentions_and_formatting(full_name: str) -> None:
        """
        Test that a group name which could ping or format a Discord message is rejected.

        The name is substituted into messages that TeX-Bot sends, so a name holding a
        mention would ping whoever that mention names each time one of them is sent.
        """
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(**{"community-group": {"full-name": full_name}})
            )

    @staticmethod
    def test_a_discord_api_log_file_within_a_missing_folder_is_rejected(
        tmp_path: Path,
    ) -> None:
        """
        Test that recording Discord API logs into a folder that does not exist is refused.

        Refusing it while validating is what stops a change naming such a file from being
        written into the configuration file, & then failing as it is applied.
        """
        with pytest.raises(ValidationError, match="does not exist"):
            SettingsSchema.model_validate(
                _config(
                    logging={
                        "discord-api": {
                            "enabled": True,
                            "file-name": str(tmp_path / "missing" / "discord.log"),
                        }
                    }
                )
            )

    @staticmethod
    def test_a_folder_is_rejected_as_the_discord_api_log_file(tmp_path: Path) -> None:
        """Test that naming a folder as the Discord API log file is refused."""
        with pytest.raises(ValidationError, match="is a folder"):
            SettingsSchema.model_validate(
                _config(logging={"discord-api": {"enabled": True, "file-name": str(tmp_path)}})
            )

    @staticmethod
    def test_an_unusable_discord_api_log_file_is_allowed_while_disabled(
        tmp_path: Path,
    ) -> None:
        """Test that the log file is only checked while Discord API logs are recorded."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(
                logging={
                    "discord-api": {
                        "enabled": False,
                        "file-name": str(tmp_path / "missing" / "discord.log"),
                    }
                }
            )
        )

        assert settings.logging.discord_api.enabled is False

    @staticmethod
    @pytest.mark.parametrize("guild_id", (10**16 - 1, 10**20, 0, -1))
    def test_invalid_discord_snowflake_is_rejected(guild_id: int) -> None:
        """Test that an ID outside the range of a Discord snowflake is rejected."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                {
                    **REQUIRED_SETTINGS,
                    "discord": {"bot-token": VALID_BOT_TOKEN, "main-guild-id": guild_id},
                }
            )

    @staticmethod
    @pytest.mark.parametrize(
        "bot_token",
        ("", "not-a-token", "short.Cl2FMQ.ZnCjm1XVW7vRze4b7Cq4se7kKWs", VALID_BOT_TOKEN[:-1]),
    )
    def test_invalid_bot_token_is_rejected(bot_token: str) -> None:
        """Test that a value not matching the Discord bot-token format is rejected."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                {
                    **REQUIRED_SETTINGS,
                    "discord": {"bot-token": bot_token, "main-guild-id": VALID_MAIN_GUILD_ID},
                }
            )

    @staticmethod
    @pytest.mark.parametrize(
        "bot_token",
        (
            "MTk4NjIyNDgzNDcxOTI1MjQ4.G_h-4y.ZnCjm1XVW7vRze4b7Cq4se7kKWs",
            "MTk4NjIyNDgzNDcxOTI1MjQ4.Cl2FMQ.ZnCjm1XVW7vRze4b7Cq4se--kKWs",
            "MTk4NjIyNDgzNDcxOTI1MjQ4.Cl2FMQ.ZnCjm1XVW7vRze4b7Cq4se__kKWs",
        ),
    )
    def test_bot_token_containing_punctuation_is_accepted(bot_token: str) -> None:
        """
        Test that a token holding hyphens or underscores anywhere within it is accepted.

        Every segment of a Discord bot token is base64url-encoded, so any of them may
        hold either character, & may hold two of them consecutively. The middle segment
        (an encoded timestamp) routinely does.
        """
        settings: SettingsSchema = SettingsSchema.model_validate(
            {
                **REQUIRED_SETTINGS,
                "discord": {"bot-token": bot_token, "main-guild-id": VALID_MAIN_GUILD_ID},
            }
        )

        assert settings.discord.bot_token.get_secret_value() == bot_token

    @staticmethod
    @pytest.mark.parametrize("lookback_days", (5, 1826))
    def test_statistics_lookback_accepts_its_range(lookback_days: int) -> None:
        """Test that a lookback within five days to five years inclusive is accepted."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(commands={"stats": {"lookback-days": lookback_days}})
        )

        assert settings.commands.stats.lookback_days == lookback_days

    @staticmethod
    @pytest.mark.parametrize("lookback_days", (4, 1827, 0, -1))
    def test_statistics_lookback_rejects_values_outside_its_range(lookback_days: int) -> None:
        """Test that a lookback outside five days to five years inclusive is rejected."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(commands={"stats": {"lookback-days": lookback_days}})
            )

    @staticmethod
    @pytest.mark.parametrize("organisation_id", ("123", "123456", "12a4", "", "1234 "))
    def test_invalid_msl_organisation_id_is_rejected(organisation_id: str) -> None:
        """Test that an organisation ID that is not four or five digits is rejected."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(
                    **{
                        "community-group": {
                            "links": {},
                            "msl": {"organisation-id": organisation_id},
                        }
                    }
                )
            )

    @staticmethod
    def test_an_unquoted_msl_organisation_id_is_accepted_as_text() -> None:
        """Test that an organisation ID written without quotes is read as its digits."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(**{"community-group": {"links": {}, "msl": {"organisation-id": 1234}}})
        )

        assert settings.community_group.msl.organisation_id == "1234"

    @staticmethod
    @pytest.mark.parametrize("raw_organisation_id", ("01234", "1_234", "0x1234", "0o1234"))
    def test_an_unquoted_msl_organisation_id_not_written_as_plain_digits_is_rejected(
        raw_organisation_id: str,
    ) -> None:
        """
        Test that an unquoted organisation ID is rejected unless written as plain digits.

        YAML reads each of these as a number whose digits differ from those written,
        so converting it to text would silently produce a different organisation ID.
        """
        PARSED_ORGANISATION_ID: Final[object] = YAML().load(raw_organisation_id)

        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(
                    **{
                        "community-group": {
                            "links": {},
                            "msl": {"organisation-id": PARSED_ORGANISATION_ID},
                        }
                    }
                )
            )

    @staticmethod
    @pytest.mark.parametrize(
        ("setting_name", "value_with_trailing_newline"),
        (("organisation-id", "1234\n"), ("auth-cookie", f"{'a' * 512}\n")),
    )
    def test_a_trailing_newline_does_not_satisfy_a_pattern(
        setting_name: str, value_with_trailing_newline: str
    ) -> None:
        r"""
        Test that a value is not accepted merely because its first line would be.

        Every pattern is anchored with `\Z` rather than `$`, so that a trailing newline
        cannot smuggle an otherwise-rejected value through. This is why the schema uses
        Python's regular-expression engine, rather than the Rust engine Pydantic
        defaults to, which does not support that anchor.
        """
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(
                    **{
                        "community-group": {
                            "links": {},
                            "msl": {setting_name: value_with_trailing_newline},
                        }
                    }
                )
            )

    @staticmethod
    def test_non_discord_webhook_url_is_rejected() -> None:
        """Test that a URL that is not a Discord webhook is rejected."""
        with pytest.raises(ValidationError, match="Discord webhook URL"):
            SettingsSchema.model_validate(
                _config(logging={"discord-channel": {"webhook-url": "https://example.com"}})
            )

    @staticmethod
    def test_discord_webhook_url_is_accepted() -> None:
        """Test that a Discord webhook URL is accepted."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(logging={"discord-channel": {"webhook-url": VALID_WEBHOOK_URL}})
        )

        assert settings.logging.discord_channel is not None
        assert str(settings.logging.discord_channel.webhook_url).startswith(
            "https://discord.com/api/webhooks/"
        )

    @staticmethod
    def test_a_sequence_of_distinct_values_is_accepted() -> None:
        """Test that a list of role names holding no repetitions is kept as written."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(
                **{
                    "community-group": {
                        "links": {},
                        "msl": {},
                        "membership-dependent-roles": ["Member", "Committee"],
                    }
                }
            )
        )

        assert settings.community_group.membership_dependent_roles == ("Member", "Committee")

    @staticmethod
    def test_duplicate_values_within_a_unique_sequence_are_rejected() -> None:
        """Test that repeating a value within a set of role names is rejected."""
        with pytest.raises(ValidationError, match="unique"):
            SettingsSchema.model_validate(
                _config(commands={"stats": {"displayed-roles": ["Member", "Member"]}})
            )

    @staticmethod
    def test_an_empty_list_of_displayed_roles_is_rejected() -> None:
        """Test that the `/stats` commands cannot be left with no roles to display."""
        with pytest.raises(ValidationError, match="at least 1 item"):
            SettingsSchema.model_validate(_config(commands={"stats": {"displayed-roles": []}}))

    @staticmethod
    @pytest.mark.parametrize("cookie_length", (512, 1000))
    def test_msl_auth_cookie_accepts_its_length_range(cookie_length: int) -> None:
        """Test that an MSL authentication cookie of 512 to 1000 characters is accepted."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(
                **{
                    "community-group": {
                        "links": {},
                        "msl": {"auth-cookie": "a" * cookie_length},
                    }
                }
            )
        )

        assert settings.community_group.msl.auth_cookie is not None
        assert (
            len(settings.community_group.msl.auth_cookie.get_secret_value()) == cookie_length
        )

    @staticmethod
    @pytest.mark.parametrize("cookie_length", (511, 1001))
    def test_msl_auth_cookie_rejects_lengths_outside_its_range(cookie_length: int) -> None:
        """
        Test that an MSL authentication cookie outside 512 to 1000 characters is rejected.

        The upper limit matches the longest value the `/config set` command accepts,
        so that every valid cookie can be set from within Discord.
        """
        with pytest.raises(ValidationError, match="MSL authentication cookie"):
            SettingsSchema.model_validate(
                _config(
                    **{
                        "community-group": {
                            "links": {},
                            "msl": {"auth-cookie": "a" * cookie_length},
                        }
                    }
                )
            )

    @staticmethod
    @pytest.mark.parametrize("link_name", LINK_SETTING_NAMES)
    def test_an_https_link_is_accepted(link_name: str) -> None:
        """Test that each link setting accepts a secure HTTPS URL."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(**{"community-group": {"links": {link_name: "https://example.com/page"}}})
        )

        assert (
            str(getattr(settings.community_group.links, link_name.replace("-", "_")))
            == "https://example.com/page"
        )

    @staticmethod
    @pytest.mark.parametrize("link_name", LINK_SETTING_NAMES)
    def test_an_insecure_http_link_is_rejected(link_name: str) -> None:
        """Test that each link setting rejects an insecure HTTP URL."""
        with pytest.raises(ValidationError, match="HTTPS URL"):
            SettingsSchema.model_validate(
                _config(
                    **{"community-group": {"links": {link_name: "http://example.com/page"}}}
                )
            )


class TestValueNormalisation:
    """Test case for values that are accepted in more than one form."""

    @staticmethod
    @pytest.mark.parametrize(
        "raw_log_level", ("DEBUG", "debug", " Debug ", "-debug-", "debug.")
    )
    def test_log_level_is_matched_case_and_punctuation_agnostically(
        raw_log_level: str,
    ) -> None:
        """Test that a log level is recognised regardless of case or stray punctuation."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(logging={"console": {"log-level": raw_log_level}})
        )

        assert settings.logging.console.log_level == LogLevel.DEBUG

    @staticmethod
    def test_unknown_log_level_is_rejected() -> None:
        """Test that a value that is not a log level is rejected."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(logging={"console": {"log-level": "NONSENSE"}})
            )

    @staticmethod
    @pytest.mark.parametrize(
        ("raw_flag", "expected_flag"),
        (
            ("once", "once"),
            ("interval", "interval"),
            (True, "once"),
            ("true", "once"),
            ("yes", "once"),
            ("on", "once"),
            ("1", "once"),
            (" Once ", "once"),
            (False, False),
            ("false", False),
            ("no", False),
            ("off", False),
            ("0", False),
        ),
    )
    def test_send_introduction_reminders_flag_is_normalised(
        raw_flag: object, expected_flag: object
    ) -> None:
        """Test that boolean-like values are treated as their canonical equivalent."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(reminders={"send-introduction-reminders": {"enabled": raw_flag}})
        )

        assert settings.reminders.send_introduction_reminders.enabled == expected_flag

    @staticmethod
    @pytest.mark.parametrize("raw_flag", ("maybe", "sometimes", "ONCE-ish"))
    def test_an_unrecognised_reminders_flag_string_is_rejected(raw_flag: str) -> None:
        """Test that a string outside the recognised options is not quietly accepted."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(reminders={"send-introduction-reminders": {"enabled": raw_flag}})
            )

    @staticmethod
    def test_lookback_days_is_exposed_as_a_period() -> None:
        """Test that the statistics lookback is usable as a length of time."""
        settings: SettingsSchema = SettingsSchema.model_validate(
            _config(commands={"stats": {"lookback-days": 14}})
        )

        assert settings.commands.stats.lookback_period == datetime.timedelta(days=14)


class TestSecrecy:
    """Test case for keeping secret settings out of logs & error messages."""

    @staticmethod
    def test_secret_values_are_masked_when_displayed() -> None:
        """Test that a secret value is not revealed by displaying the settings."""
        settings: SettingsSchema = SettingsSchema.model_validate(_config())

        assert VALID_BOT_TOKEN not in repr(settings)
        assert VALID_BOT_TOKEN not in str(settings.discord.bot_token)

    @staticmethod
    def test_secret_values_remain_readable_when_explicitly_requested() -> None:
        """Test that a secret value can still be read where it is genuinely needed."""
        settings: SettingsSchema = SettingsSchema.model_validate(_config())

        assert settings.discord.bot_token.get_secret_value() == VALID_BOT_TOKEN

    @staticmethod
    def test_rejected_secret_value_is_absent_from_scrubbed_errors() -> None:
        """Test that an invalid secret is not echoed back by a scrubbed error message."""
        invalid_token: Final[str] = "SUPER-SECRET-BUT-INVALID"  # noqa: S105

        with pytest.raises(ValidationError) as validation_error:
            SettingsSchema.model_validate(
                {
                    **REQUIRED_SETTINGS,
                    "discord": {
                        "bot-token": invalid_token,
                        "main-guild-id": VALID_MAIN_GUILD_ID,
                    },
                }
            )

        assert invalid_token not in str(
            validation_error.value.errors(include_input=False, include_url=False)
        )


class TestSettingsMetadata:
    """Test case for the metadata describing each setting to a human."""

    @staticmethod
    def test_every_setting_is_described() -> None:
        """Test that no setting is missing its help text."""
        undescribed_settings: Sequence[str] = [
            settings_name
            for settings_name, metadata in get_settings_metadata().items()
            if not metadata.description
        ]

        assert not undescribed_settings

    @staticmethod
    def test_settings_requiring_a_restart_are_exactly_those_that_cannot_be_applied() -> None:
        """
        Test that only the settings which genuinely cannot be applied need a restart.

        Flagging a setting that could be applied would send committee members away to
        restart TeX-Bot for no reason, and failing to flag one that cannot would leave
        them believing a change had taken effect when it had not.
        """
        EXPECTED_RESTART_REQUIRED_SETTINGS: Final[frozenset[str]] = frozenset(
            {
                # NOTE: Used to connect to Discord & to populate the shortcut accessors.
                "discord:bot-token",
                "discord:main-guild-id",
                # NOTE: Baked into the names & descriptions of the slash commands that
                # refer to your group, & so fixed when those commands are registered.
                "community-group:full-name",
                "community-group:short-name",
                # NOTE: Fixed when each recurring task is created during start-up.
                "community-group:msl:auto-cookie-checking:enabled",
                "community-group:msl:auto-cookie-checking:interval",
                "reminders:send-introduction-reminders:enabled",
                "reminders:send-introduction-reminders:interval",
                "reminders:send-get-roles-reminders:enabled",
                "reminders:send-get-roles-reminders:interval",
            }
        )

        assert (
            frozenset(
                settings_name
                for settings_name, metadata in get_settings_metadata().items()
                if metadata.requires_restart
            )
            == EXPECTED_RESTART_REQUIRED_SETTINGS
        )

    @staticmethod
    def test_delays_do_not_require_a_restart() -> None:
        """
        Test that the delay before a reminder is sent takes effect without a restart.

        Unlike the interval of the task that sends them, a delay is read from the
        settings accessor at the moment it is used.
        """
        SETTINGS_METADATA: Final[Mapping[str, ConfigSettingMetadata]] = get_settings_metadata()

        assert not SETTINGS_METADATA[
            "reminders:send-introduction-reminders:delay"
        ].requires_restart
        assert not SETTINGS_METADATA[
            "reminders:send-get-roles-reminders:delay"
        ].requires_restart

    @staticmethod
    def test_every_secret_setting_is_flagged() -> None:
        """Test that each setting holding a credential is marked as secret."""
        EXPECTED_SECRET_SETTINGS: Final[frozenset[str]] = frozenset(
            {
                "discord:bot-token",
                "community-group:msl:auth-cookie",
                "logging:discord-channel:webhook-url",
            }
        )

        assert (
            frozenset(
                settings_name
                for settings_name, metadata in get_settings_metadata().items()
                if metadata.secret
            )
            == EXPECTED_SECRET_SETTINGS
        )

    @staticmethod
    def test_only_settings_an_optional_section_needs_are_flagged_as_such() -> None:
        """
        Test that each setting an optional section cannot be used without names it.

        Removing such a setting removes the whole of that section with it, so flagging any
        other setting would remove settings that whoever removed it never asked to remove.
        """
        assert {
            settings_name: metadata.required_by_optional_section
            for settings_name, metadata in get_settings_metadata().items()
            if metadata.required_by_optional_section is not None
        } == {"logging:discord-channel:webhook-url": "logging:discord-channel"}

    @staticmethod
    def test_metadata_covers_every_configurable_setting() -> None:
        """Test that the metadata describes exactly the settings that can be configured."""
        from config._accessor import flatten_settings  # noqa: PLC0415

        SETTINGS_NAMES: Final[frozenset[str]] = frozenset(
            flatten_settings(SettingsSchema.model_validate(_config()))
        )

        # NOTE: Every flattened key path must name a setting that `/config` recognises,
        # including those within an optional section that has been omitted entirely.
        assert not SETTINGS_NAMES - frozenset(get_settings_metadata())
        assert not frozenset(get_settings_metadata()) - SETTINGS_NAMES


def test_minimal_config_fixture_matches_the_required_settings() -> None:
    """Test that the shared minimal configuration holds exactly what the schema requires."""
    assert "bot-token" in MINIMAL_CONFIG
    assert "main-guild-id" in MINIMAL_CONFIG


class TestNonStringValues:
    """Test case for values given as the wrong type entirely."""

    @staticmethod
    @pytest.mark.parametrize("raw_duration", (30, 1.5, True, None, ["1h"]))
    def test_a_duration_that_is_not_a_string_is_rejected(raw_duration: object) -> None:
        """Test that a duration must be written as a string, not a bare number."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(commands={"strike": {"timeout-duration": raw_duration}})
            )

    @staticmethod
    @pytest.mark.parametrize("raw_log_level", (10, None, ["DEBUG"]))
    def test_a_log_level_that_is_not_a_string_is_rejected(raw_log_level: object) -> None:
        """Test that a log level must be written as one of its names."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(logging={"console": {"log-level": raw_log_level}})
            )

    @staticmethod
    @pytest.mark.parametrize("raw_flag", (42, None, ["once"], 0, 1))
    def test_an_unrecognised_reminders_flag_is_rejected(raw_flag: object) -> None:
        """
        Test that a send-introduction-reminders value outside its options is rejected.

        `0` is included because Pydantic would otherwise accept it as `False` while
        rejecting the `1` its author would pair it with, silently disabling introduction
        reminders for anyone who wrote them as numbers.
        """
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(reminders={"send-introduction-reminders": {"enabled": raw_flag}})
            )

    @staticmethod
    def test_a_webhook_url_that_is_not_a_url_is_rejected() -> None:
        """Test that the Discord log-channel webhook must be a URL."""
        with pytest.raises(ValidationError):
            SettingsSchema.model_validate(
                _config(logging={"discord-channel": {"webhook-url": 42}})
            )
