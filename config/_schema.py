"""
Pydantic schema declaring every configuration setting TeX-Bot understands.

This module is the single source of truth for the deployment configuration:
the shape of `tex-bot-deployment.yaml`, the type & constraints of every setting,
each setting's default value, and the metadata used to render the `/config` command
(help text, whether a restart is required, and whether the value is a secret).

Nothing in this module reads or writes files; it only describes & validates data.

NOTE: Annotations here are deliberately *not* deferred into `if TYPE_CHECKING:` blocks.
Pydantic evaluates field annotations at model-build time,
so every name used within a field annotation must be importable at runtime.
"""

import datetime
import os
import re
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, NamedTuple, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,  # NOTE: Pydantic resolves field annotations at runtime  # noqa: TC002
    model_validator,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence
    from typing import Final

    from pydantic.fields import FieldInfo


__all__: Sequence[str] = (
    "AutoCookieCheckingSettings",
    "CommandsSettings",
    "CommunityGroupSettings",
    "ConfigSettingMetadata",
    "ConsoleLoggingSettings",
    "DiscordAPILoggingSettings",
    "DiscordChannelLoggingSettings",
    "DiscordSettings",
    "DiscordWebhookURL",
    "LinksSettings",
    "LogLevel",
    "LoggingSettings",
    "MSLSettings",
    "PingCommandSettings",
    "ReminderSettings",
    "RemindersSettings",
    "SendIntroductionRemindersFlag",
    "SendIntroductionRemindersSettings",
    "SettingsSchema",
    "StatsCommandSettings",
    "StrikeCommandSettings",
    "get_settings_metadata",
    "nested_settings_model_of",
    "setting_names_within",
)


class LogLevel(StrEnum):
    """The set of valid values for any log-level configuration setting."""

    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


SendIntroductionRemindersFlag = Literal["once", "interval", False]


def _to_kebab_case(field_name: str) -> str:
    """Convert a Python field name into the kebab-case key used within the YAML file."""
    return field_name.replace("_", "-")


def _parse_log_level(value: object) -> object:
    """Normalise a raw log-level value, matching it case & punctuation agnostically."""
    if not isinstance(value, str):
        return value

    return value.upper().strip(" \n\t-_.")


def _parse_send_introduction_reminders_flag(value: object) -> object:
    """
    Normalise a raw send-introduction-reminders value into its canonical form.

    Truthy boolean-like values are treated as `"once"`,
    because sending a single reminder is the historic behaviour of enabling this setting.
    """
    if isinstance(value, bool):
        return "once" if value else False

    if not isinstance(value, str):
        # NOTE: Pydantic's `Literal` would otherwise accept `0` as `False` (though never
        # `1` as `once`), so `enabled: 0` would silently disable introduction reminders
        # while the `enabled: 1` its author would pair it with was rejected.
        NON_STRING_FLAG_MESSAGE: str = (
            "Value should be 'once', 'interval', or a boolean ('true'/'false')"
        )
        # NOTE: Deliberately a `ValueError` despite describing a wrong type: Pydantic
        # converts only `ValueError` & `AssertionError` into validation errors, so a
        # `TypeError` would propagate uncaught & abandon the whole reload.
        raise ValueError(NON_STRING_FLAG_MESSAGE)  # noqa: TRY004

    NORMALISED_VALUE: str = value.lower().strip()

    if NORMALISED_VALUE in ("once", "interval"):
        return NORMALISED_VALUE

    if NORMALISED_VALUE in ("true", "yes", "on", "1"):
        return "once"

    if NORMALISED_VALUE in ("false", "no", "off", "0"):
        return False

    return value


def _parse_organisation_id(value: object) -> object:
    """Convert an organisation ID written without quotes into the text it is meant as."""
    # NOTE: An exact type check, rather than `isinstance()`, because ruamel.yaml reads
    # `01234`, `1_234` & `0x1234` as subclasses of `int`. Converting one of those would
    # silently produce a different ID, so they are left to be rejected as non-text.
    return str(value) if type(value) is int else value


_TIME_DELTA_MATCHER: re.Pattern[str] = re.compile(
    r"\A(?:(?P<weeks>(?:\d*\.)?\d+)w)?"
    r"(?:(?P<days>(?:\d*\.)?\d+)d)?"
    r"(?:(?P<hours>(?:\d*\.)?\d+)h)?"
    r"(?:(?P<minutes>(?:\d*\.)?\d+)m)?"
    r"(?:(?P<seconds>(?:\d*\.)?\d+)s)?\Z",
    re.IGNORECASE,
)

# NOTE: Discord will not disable a member's communication more than 28 days into the
# future, & rejects any attempt to do so.
# See <https://docs.discord.com/developers/resources/guild#guild-member-object>.
MAXIMUM_DISCORD_TIMEOUT_DURATION: Final[datetime.timedelta] = datetime.timedelta(days=28)


def _parse_time_delta(value: object) -> object:
    """
    Parse a delay/interval string, in the format `<weeks>w<days>d<hours>h<minutes>m<seconds>s`.

    NOTE: Time resolutions must be given in descending order of size
    (so `1h30m` is accepted, whereas `30m1h` is not).

    NOTE: Capital letters & spaces are ignored (so `1H 30M` is accepted), as they were
    when these settings were read from environment variables.

    NOTE: A deviation from the previous StrictYAML implementation, which required time
    resolutions in *ascending* order of size, so accepted `30m1h` but rejected `1h30m`.

    NOTE: A further deviation from that previous implementation:
    an empty string is rejected rather than silently parsed as a zero-length duration.
    Durations that may not be zero-length are declared as `PositiveTimeDelta`
    (or `DiscordTimeoutDuration`, which is additionally bounded above);
    this parser itself accepts a zero-length duration written explicitly (`0s`).
    """
    if isinstance(value, datetime.timedelta):
        return value

    if not isinstance(value, str):
        # NOTE: Pydantic would otherwise accept a bare number as a count of seconds, so
        # `timeout-duration: 24` would silently mean 24 seconds rather than the 24 hours
        # its author almost certainly intended. Requiring a unit removes the ambiguity,
        # and matches the string `'24'` already being rejected for the same reason.
        NON_STRING_TIME_DELTA_MESSAGE: str = (
            "Value should be a delay/interval string, in the format "
            "'<weeks>w<days>d<hours>h<minutes>m<seconds>s', including the unit of each part"
        )
        # NOTE: Deliberately a `ValueError` despite describing a wrong type: Pydantic
        # converts only `ValueError` & `AssertionError` into validation errors, so a
        # `TypeError` would propagate uncaught & abandon the whole reload.
        raise ValueError(NON_STRING_TIME_DELTA_MESSAGE)  # noqa: TRY004

    match: re.Match[str] | None = _TIME_DELTA_MATCHER.fullmatch("".join(value.split()))
    if match is None or not any(match.groupdict().values()):
        # NOTE: Raising here (rather than deferring to Pydantic's own timedelta parsing)
        # keeps the set of accepted values identical to the documented format:
        # Pydantic would otherwise also accept ISO-8601 durations & `HH:MM:SS` strings.
        INVALID_TIME_DELTA_MESSAGE: str = (
            "Value should be a delay/interval string, in the format "
            "'<weeks>w<days>d<hours>h<minutes>m<seconds>s' "
            "(with time resolutions given in descending order of size)"
        )
        raise ValueError(INVALID_TIME_DELTA_MESSAGE)

    overflow_error: OverflowError
    try:
        return datetime.timedelta(
            **{
                time_resolution_name: float(raw_time_resolution_value)
                for time_resolution_name, raw_time_resolution_value in (
                    match.groupdict().items()
                )
                if raw_time_resolution_value
            }
        )
    except OverflowError as overflow_error:
        # NOTE: Converted to a `ValueError` for the same reason as above: Pydantic would
        # otherwise let the `OverflowError` propagate uncaught & abandon the whole reload.
        TOO_LONG_TIME_DELTA_MESSAGE: str = (
            "Value should be a delay/interval short enough to be held as a length of time"
        )
        raise ValueError(TOO_LONG_TIME_DELTA_MESSAGE) from overflow_error


def _ensure_positive_time_delta(value: datetime.timedelta) -> datetime.timedelta:
    """
    Ensure the given duration is longer than zero.

    A zero-length interval would cause the recurring task looping upon it to run
    continuously, without ever pausing between one execution & the next. A zero-length
    moderation timeout would expire the instant it was applied, silently applying no
    moderation action at all.
    """
    if value <= datetime.timedelta(0):
        NON_POSITIVE_TIME_DELTA_MESSAGE: str = (
            "Value should be a delay/interval string describing a duration longer than zero"
        )
        raise ValueError(NON_POSITIVE_TIME_DELTA_MESSAGE)

    return value


def _ensure_within_discord_timeout_limit(
    value: datetime.timedelta,
) -> datetime.timedelta:
    """
    Ensure the given duration is one that Discord will actually apply as a timeout.

    Pycord performs no check of its own before sending the request, so an over-long
    duration would otherwise be caught only by Discord itself, surfacing as an opaque
    HTTP error at the moment a committee-member tried to apply a strike.
    """
    if value > MAXIMUM_DISCORD_TIMEOUT_DURATION:
        EXCESSIVE_TIMEOUT_DURATION_MESSAGE: str = (
            "Value should be a duration string describing a duration "
            "no longer than 28 days (the longest timeout Discord will apply)"
        )
        raise ValueError(EXCESSIVE_TIMEOUT_DURATION_MESSAGE)

    return value


def _ensure_discord_webhook_url(value: HttpUrl) -> HttpUrl:
    """Ensure the given URL refers to a Discord webhook."""
    if not str(value).startswith("https://discord.com/api/webhooks/"):
        NOT_A_DISCORD_WEBHOOK_URL_MESSAGE: str = (
            "Value should be a Discord webhook URL "
            "(beginning with 'https://discord.com/api/webhooks/')"
        )
        raise ValueError(NOT_A_DISCORD_WEBHOOK_URL_MESSAGE)

    return value


def _ensure_https_url(value: HttpUrl) -> HttpUrl:
    """Ensure the given URL is a secure HTTPS URL."""
    if value.scheme != "https":
        NOT_AN_HTTPS_URL_MESSAGE: str = (
            "Value should be an HTTPS URL (beginning with 'https://')"
        )
        raise ValueError(NOT_AN_HTTPS_URL_MESSAGE)

    return value


def _ensure_matches(
    value: SecretStr, matcher: re.Pattern[str], expected_description: str
) -> SecretStr:
    """
    Ensure the given secret value matches the given pattern.

    The secret value itself is never included within the raised error message.
    """
    if matcher.fullmatch(value.get_secret_value()) is None:
        NON_MATCHING_VALUE_MESSAGE: str = f"Value should be {expected_description}"
        raise ValueError(NON_MATCHING_VALUE_MESSAGE)

    return value


def _ensure_unique(value: tuple[str, ...]) -> tuple[str, ...]:
    """Ensure the given sequence of values contains no duplicates."""
    if len(set(value)) != len(value):
        DUPLICATE_VALUES_MESSAGE: str = "Value should be a sequence of unique values"
        raise ValueError(DUPLICATE_VALUES_MESSAGE)

    return value


type TimeDelta = Annotated[datetime.timedelta, BeforeValidator(_parse_time_delta)]
type PositiveTimeDelta = Annotated[
    datetime.timedelta,
    BeforeValidator(_parse_time_delta),
    AfterValidator(_ensure_positive_time_delta),
]
type DiscordTimeoutDuration = Annotated[
    datetime.timedelta,
    BeforeValidator(_parse_time_delta),
    AfterValidator(_ensure_positive_time_delta),
    AfterValidator(_ensure_within_discord_timeout_limit),
]
type UniqueStrSequence = Annotated[tuple[str, ...], AfterValidator(_ensure_unique)]
type DiscordWebhookURL = Annotated[HttpUrl, AfterValidator(_ensure_discord_webhook_url)]
type HttpsURL = Annotated[HttpUrl, AfterValidator(_ensure_https_url)]
type DiscordSnowflake = Annotated[int, Field(ge=10**16, lt=10**20)]
type NormalisedLogLevel = Annotated[LogLevel, BeforeValidator(_parse_log_level)]


class _BaseSettingsSchema(BaseModel):
    """Common configuration shared by every section of the settings schema."""

    model_config = ConfigDict(
        alias_generator=_to_kebab_case,
        extra="forbid",
        frozen=True,
        # NOTE: Pydantic's default regex engine is Rust's, which rejects Python-only anchors
        # (such as `\Z`). Using Python's own engine keeps every pattern below identical to
        # the one it replaces, rather than requiring subtly different equivalents.
        regex_engine="python-re",
    )


class ConsoleLoggingSettings(_BaseSettingsSchema):
    """Settings controlling how logs are emitted to the console output stream."""

    log_level: NormalisedLogLevel = Field(
        default=LogLevel.INFO,
        description=(
            "The minimum level that logs must meet "
            "in order to be logged to the console output stream."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )


class DiscordChannelLoggingSettings(_BaseSettingsSchema):
    """Settings controlling how logs are relayed to a Discord log channel."""

    webhook_url: DiscordWebhookURL = Field(
        description=(
            "The webhook URL of the Discord text channel where error logs should be sent.\n"
            "Error logs will always be sent to the console; "
            "this setting allows them to also be sent to a Discord log channel."
        ),
        json_schema_extra={"requires_restart": False, "secret": True},
    )
    log_level: NormalisedLogLevel = Field(
        default=LogLevel.WARNING,
        description=(
            "The minimum level that logs must meet "
            "in order to be logged to the Discord log channel."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )


class DiscordAPILoggingSettings(_BaseSettingsSchema):
    """Settings controlling how logs emitted by the Discord API wrapper are handled."""

    enabled: bool = Field(
        default=False,
        description="Whether logs emitted by the Discord API wrapper should be recorded.",
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    log_level: NormalisedLogLevel = Field(
        default=LogLevel.INFO,
        description=(
            "The minimum level that Discord API logs must meet in order to be recorded."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    file_name: str = Field(
        default="discord.log",
        min_length=1,
        description=(
            "The name of the file that Discord API logs should be written to.\n"
            "The folder holding this file must already exist."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )

    @model_validator(mode="after")
    def _ensure_log_file_can_be_written(self) -> DiscordAPILoggingSettings:
        """
        Refuse a log file that could not be opened, once recording is enabled.

        Checked while validating, rather than only when the file is opened, so that a
        change naming an unusable file is refused before it is written or applied.
        """
        if not self.enabled:
            return self

        LOG_FILE_PATH: Final[Path] = Path(self.file_name)

        if not LOG_FILE_PATH.parent.is_dir():
            MISSING_FOLDER_MESSAGE: Final[str] = (
                f"The folder {str(LOG_FILE_PATH.parent)!r} does not exist, "
                "so the Discord API log file cannot be created within it."
            )
            raise ValueError(MISSING_FOLDER_MESSAGE)

        if LOG_FILE_PATH.is_dir():
            FOLDER_NOT_FILE_MESSAGE: Final[str] = (
                f"{self.file_name!r} is a folder, so it cannot be used as the log file."
            )
            raise ValueError(FOLDER_NOT_FILE_MESSAGE)

        if not os.access(
            LOG_FILE_PATH if LOG_FILE_PATH.exists() else LOG_FILE_PATH.parent, os.W_OK
        ):
            NOT_WRITABLE_MESSAGE: Final[str] = (
                f"TeX-Bot is not allowed to write to {self.file_name!r}."
            )
            raise ValueError(NOT_WRITABLE_MESSAGE)

        return self


class LoggingSettings(_BaseSettingsSchema):
    """Settings controlling every logging destination TeX-Bot can write to."""

    console: ConsoleLoggingSettings = Field(default_factory=ConsoleLoggingSettings)
    discord_channel: DiscordChannelLoggingSettings | None = Field(
        default=None,
        description=(
            "Settings for relaying error logs to a Discord log channel. "
            "Omit this section entirely to disable Discord log-channel logging."
        ),
    )
    discord_api: DiscordAPILoggingSettings = Field(default_factory=DiscordAPILoggingSettings)


class DiscordSettings(_BaseSettingsSchema):
    """Settings describing how TeX-Bot connects to Discord."""

    bot_token: Annotated[
        SecretStr,
        AfterValidator(
            lambda token: _ensure_matches(
                token,
                # NOTE: Every segment is base64url-encoded, so any of them may contain
                # `-` or `_`: the middle segment (an encoded timestamp) routinely does.
                re.compile(
                    r"\A([A-Za-z0-9_-]{24,26})\.([A-Za-z0-9_-]{6})\.([A-Za-z0-9_-]{27,38})\Z"
                ),
                "a Discord bot token",
            )
        ),
    ] = Field(
        description=(
            "The Discord token for the bot you created (available on your bot's page "
            "within the Discord developer portal: "
            "<https://discord.com/developers/applications>)."
        ),
        json_schema_extra={"requires_restart": True, "secret": True},
    )
    main_guild_id: DiscordSnowflake = Field(
        description="The ID of your community group's main Discord guild.",
        json_schema_extra={"requires_restart": True, "secret": False},
    )


class LinksSettings(_BaseSettingsSchema):
    """Settings holding the external links referenced within TeX-Bot's messages."""

    purchase_membership: HttpsURL | None = Field(
        default=None,
        description=(
            "The link to the page where guests can purchase a full membership "
            "to join your community group."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    membership_perks: HttpsURL | None = Field(
        default=None,
        description=(
            "The link to the page where guests can find out information about the perks "
            "they will receive once they purchase a membership to your community group."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    moderation_policy: HttpsURL | None = Field(
        default=None,
        description="The link to your group's Discord guild moderation policy document.",
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    custom_discord_invite_link: HttpsURL | None = Field(
        default=None,
        description=(
            "A custom invite link to your group's Discord guild, "
            "used in place of one generated by TeX-Bot."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )


class AutoCookieCheckingSettings(_BaseSettingsSchema):
    """Settings controlling the automatic checking of the MSL authentication cookie."""

    enabled: bool = Field(
        default=False,
        description=(
            "Whether the MSL authentication cookie should be automatically checked "
            "to determine whether it is still valid."
        ),
        json_schema_extra={"requires_restart": True, "secret": False},
    )
    interval: PositiveTimeDelta = Field(
        default=datetime.timedelta(minutes=10),
        description="The interval of time between checking the MSL authentication cookie.",
        json_schema_extra={"requires_restart": True, "secret": False},
    )
    warning_cooldown: TimeDelta = Field(
        default=datetime.timedelta(hours=1),
        description=(
            "The minimum time between repeated warnings that the MSL authentication cookie "
            "is not working, while it stays broken.\n"
            "Use `0s` to send a warning on every check.\n"
            "Is ignored if `enabled` **=** `false`."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )


class MSLSettings(_BaseSettingsSchema):
    """Settings describing how TeX-Bot authenticates with your group's MSL website."""

    organisation_id: Annotated[str | None, BeforeValidator(_parse_organisation_id)] = Field(
        default=None,
        pattern=r"\A\d{4,5}\Z",
        description="The ID of your community group's organisation on your MSL website.",
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    auth_cookie: (
        Annotated[
            SecretStr,
            AfterValidator(
                lambda cookie: _ensure_matches(
                    cookie,
                    # NOTE: At most 1000 characters, because that is the longest value
                    # the `/config set` command accepts.
                    re.compile(r"\A[\w-]{512,1000}\Z"),
                    "an MSL authentication cookie",
                )
            ),
        ]
        | None
    ) = Field(
        default=None,
        description=(
            "The MSL authentication session cookie.\n"
            "This should authenticate TeX-Bot to view your group's members-list, "
            "as if it were logged in to the website as a committee member.\n"
            "This can be extracted from your web-browser after manually logging in "
            "to view your members-list yourself: "
            "it will probably be listed as a cookie named `.AspNet.SharedCookie`."
        ),
        json_schema_extra={"requires_restart": False, "secret": True},
    )
    auto_cookie_checking: AutoCookieCheckingSettings = Field(
        default_factory=AutoCookieCheckingSettings
    )


class CommunityGroupSettings(_BaseSettingsSchema):
    """Settings describing the community group that TeX-Bot is deployed for."""

    full_name: str | None = Field(
        default=None,
        # NOTE: Only characters that cannot form a Discord mention or Markdown formatting are allowed, because this is substituted into messages that TeX-Bot sends
        pattern=r"\A[A-Za-z0-9 '&!?:,.#%\"-]{1,50}\Z",
        description=(
            "The full name of your community group; do **NOT** use an abbreviation.\n"
            "This is substituted into many error/welcome messages "
            "sent into your Discord guild by TeX-Bot.\n"
            "It may only contain letters, numbers, spaces & the characters "
            "`' & ! ? : , . # % \" -`.\n"
            "If this is not set, the group's full name will be retrieved "
            "from the name of your group's Discord guild."
        ),
        # NOTE: Requires a restart because the name of the ID argument to `/make-member`
        # is derived from this, & so is fixed when that command is registered.
        json_schema_extra={"requires_restart": True, "secret": False},
    )
    short_name: str | None = Field(
        default=None,
        pattern=r"\A(?!.*['&!?:,.#%\"-]['&!?:,.#%\"-].*)(?:[A-Za-z0-9'&!?:,.#%\"-]+)\Z",
        description=(
            "The short colloquial name of your community group; it is recommended "
            "that you set this to be an abbreviation of your group's name.\n"
            "If this is not set, the group's short name will be determined "
            "from your group's full name."
        ),
        # NOTE: Requires a restart because the descriptions of the `/stats` commands are
        # derived from this, & so are fixed when those commands are registered.
        json_schema_extra={"requires_restart": True, "secret": False},
    )
    membership_dependent_roles: UniqueStrSequence = Field(
        # NOTE: Defaults to no roles, rather than being absent, so that consumers can
        # always iterate it or test membership of it without a null check first.
        default=(),
        description=(
            "The names of the roles that should only be held "
            "by members of your community group."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    links: LinksSettings = Field(default_factory=LinksSettings)
    msl: MSLSettings = Field(default_factory=MSLSettings)


class PingCommandSettings(_BaseSettingsSchema):
    """Settings controlling the behaviour of the `/ping` command."""

    easter_egg_probability: float = Field(
        default=0.01,
        ge=0,
        le=1,
        description=(
            "The probability that the rarer ping command response will be sent "
            "instead of the normal one."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )


class StatsCommandSettings(_BaseSettingsSchema):
    """Settings controlling the behaviour of the `/stats` command."""

    lookback_days: float = Field(
        default=30.0,
        ge=5,
        le=1826,
        description=(
            "The number of days to look back over messages sent, to generate statistics data."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    displayed_roles: UniqueStrSequence = Field(
        # NOTE: At least one role, because the `/stats` bar charts cannot be drawn
        # without any bars.
        min_length=1,
        default=(
            "Committee",
            "Committee-Elect",
            "Student Rep",
            "Member",
            "Guest",
            "Server Booster",
            "Foundation Year",
            "First Year",
            "Second Year",
            "Final Year",
            "Year In Industry",
            "Year Abroad",
            "PGT",
            "PGR",
            "Alumnus/Alumna",
            "Postdoc",
            "Quiz Victor",
        ),
        description=(
            "The names of the roles to gather statistics about, to display in bar charts."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )

    @property
    def lookback_period(self) -> datetime.timedelta:
        """
        The period of time to look back over messages sent, to generate statistics data.

        Held within the configuration file as a plain number of days, because that reads
        far more naturally than a duration string for a value of this size.
        """
        return datetime.timedelta(days=self.lookback_days)


class StrikeCommandSettings(_BaseSettingsSchema):
    """Settings controlling the behaviour of the `/strike` command."""

    performed_manually_warning_location: str = Field(
        default="DM",
        min_length=1,
        description=(
            "The name of the channel that warning messages will be sent to, when a "
            "committee-member manually applies a moderation action "
            "(instead of using the `/strike` command).\n"
            "This can be the name of **ANY** Discord channel "
            "(so the offending person *will* be able to see these messages "
            "if a public channel is chosen), or the value `DM` "
            "(which indicates the messages will be sent to the committee-member's DMs)."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    timeout_duration: DiscordTimeoutDuration = Field(
        default=datetime.timedelta(hours=24),
        description=(
            "The amount of time to timeout a user for, when using the `/strike` command.\n"
            "Discord will not apply a timeout longer than 28 days."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    reported_message_destination_channel: str = Field(
        default="discord",
        min_length=1,
        description=(
            "The name of the channel that reported messages should be sent to for review."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )


class CommandsSettings(_BaseSettingsSchema):
    """Settings controlling the behaviour of TeX-Bot's individual commands."""

    ping: PingCommandSettings = Field(default_factory=PingCommandSettings)
    stats: StatsCommandSettings = Field(default_factory=StatsCommandSettings)
    strike: StrikeCommandSettings = Field(default_factory=StrikeCommandSettings)


class SendIntroductionRemindersSettings(_BaseSettingsSchema):
    """Settings controlling the reminders sent to Discord members that are not inducted."""

    enabled: Annotated[
        SendIntroductionRemindersFlag,
        BeforeValidator(_parse_send_introduction_reminders_flag),
    ] = Field(
        default="once",
        description=(
            "Whether introduction reminders will be sent to Discord members "
            "that are not inducted, saying that they need to send an introduction "
            "to be allowed access.\n"
            "Use `once` to send a single reminder, `interval` to send them repeatedly, "
            "or `false` to disable them entirely."
        ),
        json_schema_extra={"requires_restart": True, "secret": False},
    )
    delay: TimeDelta = Field(
        default=datetime.timedelta(hours=40),
        description=(
            "How long to wait after a user joins your guild, before sending them "
            "the first/only message reminding them to send an introduction.\n"
            "Is ignored if `enabled` **=** `false`."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    interval: PositiveTimeDelta = Field(
        default=datetime.timedelta(hours=6),
        description=(
            "The interval of time between sending out reminders to Discord members "
            "that are not inducted.\n"
            "Is ignored unless `enabled` **=** `interval`."
        ),
        json_schema_extra={"requires_restart": True, "secret": False},
    )


class ReminderSettings(_BaseSettingsSchema):
    """Settings controlling the reminders sent to Discord members that have been inducted."""

    enabled: bool = Field(
        default=True,
        description=(
            "Whether reminders will be sent to Discord members that have been inducted, "
            "saying that they can get opt-in roles. "
            "(This message will only be sent once per Discord member.)"
        ),
        json_schema_extra={"requires_restart": True, "secret": False},
    )
    delay: TimeDelta = Field(
        default=datetime.timedelta(hours=40),
        description=(
            "How long to wait after a user is inducted, before sending them the message "
            "telling them to get some opt-in roles.\n"
            "Is ignored if `enabled` **=** `false`."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )
    interval: PositiveTimeDelta = Field(
        default=datetime.timedelta(hours=24),
        description=(
            "The interval of time between checking for Discord members "
            "that should be sent a get-roles reminder.\n"
            "Is ignored if `enabled` **=** `false`."
        ),
        json_schema_extra={"requires_restart": True, "secret": False},
    )


class RemindersSettings(_BaseSettingsSchema):
    """Settings controlling every kind of reminder that TeX-Bot can send."""

    send_introduction_reminders: SendIntroductionRemindersSettings = Field(
        default_factory=SendIntroductionRemindersSettings
    )
    send_get_roles_reminders: ReminderSettings = Field(default_factory=ReminderSettings)


class SettingsSchema(_BaseSettingsSchema):
    """The complete set of configuration settings that TeX-Bot understands."""

    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    discord: DiscordSettings
    community_group: CommunityGroupSettings = Field(default_factory=CommunityGroupSettings)
    commands: CommandsSettings = Field(default_factory=CommandsSettings)
    reminders: RemindersSettings = Field(default_factory=RemindersSettings)
    auto_add_committee_to_threads: bool = Field(
        default=True,
        description=(
            "Whether committee members should be automatically added "
            "to any newly created threads."
        ),
        json_schema_extra={"requires_restart": False, "secret": False},
    )


class ConfigSettingMetadata(NamedTuple):
    """The information describing a single configuration setting to a human."""

    description: str | None
    requires_restart: bool
    secret: bool
    holds_text: bool

    # NOTE: The key path of the optional section that cannot be used without this setting,
    # if there is one. Removing this setting removes the whole of that section with it.
    required_by_optional_section: str | None = None


def _holds_text(annotation: object) -> bool:
    """
    Whether the given field annotation accepts text, & only text.

    Used to keep a value that merely looks like a number
    (an organisation ID of `1234`, for example) as the text it is declared to be.
    """
    if annotation is str:
        return True

    ANNOTATION_ARGUMENTS: Final[tuple[object, ...]] = get_args(annotation)

    # NOTE: Every member of the annotation must be checked, rather than merely testing
    # whether it contains `str`, so that a *sequence* of strings is not mistaken for one.
    return bool(ANNOTATION_ARGUMENTS) and all(
        annotation_argument is str or annotation_argument is type(None)
        for annotation_argument in ANNOTATION_ARGUMENTS
    )


def nested_settings_model_of(field: FieldInfo) -> type[BaseModel] | None:
    """
    Return the settings section that the given field holds, if it holds one at all.

    A field's annotation may be a union (an optional section, for example), so every
    member of it must be searched to find the nested model it may contain.
    """
    return next(
        (
            annotation_argument
            for annotation_argument in (get_args(field.annotation) or (field.annotation,))
            if isinstance(annotation_argument, type)
            and issubclass(annotation_argument, BaseModel)
        ),
        None,
    )


def _walk_settings_metadata(
    model: type[BaseModel], prefix: str = "", optional_section: str | None = None
) -> Iterator[tuple[str, ConfigSettingMetadata]]:
    """
    Yield the metadata of every individual setting declared within the given model.

    The given model is held within the given optional section, if it is held within one.
    """
    field_name: str
    field: FieldInfo
    for field_name, field in model.model_fields.items():
        KEY_PATH: str = f"{prefix}{field_name.replace('_', '-')}"

        nested_model: type[BaseModel] | None = nested_settings_model_of(field)
        if nested_model is not None:
            yield from _walk_settings_metadata(
                nested_model,
                prefix=f"{KEY_PATH}:",
                optional_section=(
                    KEY_PATH if type(None) in get_args(field.annotation) else optional_section
                ),
            )
            continue

        EXTRA: Mapping[str, object] = (
            field.json_schema_extra if isinstance(field.json_schema_extra, dict) else {}
        )

        yield (
            KEY_PATH,
            ConfigSettingMetadata(
                description=field.description,
                requires_restart=EXTRA.get("requires_restart") is True,
                secret=EXTRA.get("secret") is True,
                holds_text=_holds_text(field.annotation),
                required_by_optional_section=(
                    optional_section if field.is_required() else None
                ),
            ),
        )


def setting_names_within(model: type[BaseModel], prefix: str = "") -> Iterator[str]:
    """
    Yield the key path of every individual setting declared within the given model.

    Derived from the same walk that produces the settings metadata, so that a name
    yielded here is always one that the `/config` command recognises.
    """
    key_path: str
    for key_path, _ in _walk_settings_metadata(model, prefix=prefix):
        yield key_path


def get_settings_metadata() -> Mapping[str, ConfigSettingMetadata]:
    """
    Return the metadata of every configuration setting, keyed by its key path.

    Derived from the schema itself, so that the help text, restart requirements &
    secrecy of each setting cannot drift out of step with the settings that exist.
    """
    return dict(_walk_settings_metadata(SettingsSchema))
