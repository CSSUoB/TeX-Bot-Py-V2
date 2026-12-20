"""Changing individual settings within the deployment configuration file."""

import datetime
from typing import TYPE_CHECKING

from pydantic import SecretStr, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from exceptions import (
    InvalidSettingsFileError,
    SettingsFileChangedError,
    SettingsFileNotFoundError,
    SettingsValidationError,
    UnknownSettingError,
)

from ._accessor import flatten_settings
from ._document import SettingsDocument
from ._schema import SettingsSchema, get_settings_metadata

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path
    from typing import Final

    from ._schema import ConfigSettingMetadata


__all__: Sequence[str] = (
    "SETTING_NAME_SEPARATOR",
    "documented_setting_names",
    "format_file_difference",
    "format_setting_value",
    "parse_setting_value",
    "setting_metadata",
    "validated_document_with_setting_removed",
    "validated_document_with_setting_set",
)


SETTING_NAME_SEPARATOR: Final[str] = ":"

REDACTED_VALUE_DISPLAY: Final[str] = "\\*\\*\\*\\*\\*\\* _(hidden)_"

UNSET_VALUE_DISPLAY: Final[str] = "_(not set)_"

_NULL_LITERALS: Final[frozenset[str]] = frozenset({"null", "~"})


def documented_setting_names() -> Sequence[str]:
    """Return the name of every setting that can be viewed or changed, in order."""
    return sorted(get_settings_metadata())


def _key_path_of(setting_name: str) -> Sequence[str]:
    if setting_name not in get_settings_metadata():
        raise UnknownSettingError(setting_name)

    return setting_name.split(SETTING_NAME_SEPARATOR)


def _read_as_yaml(raw_value: str) -> object:
    try:
        # NOTE: The safe parser, because this is user input.
        return YAML(typ="safe", pure=True).load(raw_value)
    except YAMLError:
        return None


def parse_setting_value(setting_name: str, raw_value: str) -> object:
    """
    Convert the text a committee member typed into the value to write into the file.

    The text is read as YAML, as if typed into the file. A setting that holds text is kept
    as text (so `1234` stays a string), and `null` or `~` clears any setting.
    """
    PARSED_VALUE: Final[object] = _read_as_yaml(raw_value)

    if raw_value.strip().lower() in _NULL_LITERALS:
        return None

    if setting_metadata(setting_name).holds_text:
        return PARSED_VALUE if isinstance(PARSED_VALUE, str) else raw_value

    if isinstance(PARSED_VALUE, dict):  # NOTE: Text holding a colon parses as a mapping
        return raw_value

    if PARSED_VALUE is None:  # NOTE: Text starting with `#`, or that is not valid YAML
        return raw_value

    return PARSED_VALUE


def _format_duration(duration: datetime.timedelta) -> str:
    remaining_seconds: float = duration.total_seconds()
    if remaining_seconds <= 0:
        return "0s"

    formatted_duration: str = ""

    unit_name: str
    seconds_within_unit: int
    for unit_name, seconds_within_unit in (("d", 86400), ("h", 3600), ("m", 60)):
        unit_count: int = int(remaining_seconds // seconds_within_unit)
        if unit_count:
            formatted_duration += f"{unit_count}{unit_name}"
            remaining_seconds -= unit_count * seconds_within_unit

    if remaining_seconds:
        formatted_duration += f"{remaining_seconds:g}s"

    return formatted_duration


def format_setting_value(value: object, *, secret: bool) -> str:
    """Render the value of a single setting into something readable, hiding secrets."""
    if value is None:
        return UNSET_VALUE_DISPLAY

    if secret or isinstance(value, SecretStr):
        return REDACTED_VALUE_DISPLAY

    if isinstance(value, datetime.timedelta):
        return f"`{_format_duration(value)}`"

    if isinstance(value, tuple):
        return ", ".join(f"`{single_value}`" for single_value in value) or UNSET_VALUE_DISPLAY

    if isinstance(value, bool):
        return f"`{str(value).lower()}`"

    return f"`{value}`"


def _snapshot_of(document: SettingsDocument) -> SettingsSchema:
    validation_error: ValidationError
    try:
        return SettingsSchema.model_validate(document.raw)
    except ValidationError as validation_error:
        raise SettingsValidationError(
            document.format_validation_error(validation_error)
        ) from validation_error


def _validated(document: SettingsDocument) -> SettingsDocument:
    _snapshot_of(document)

    return document


def format_file_difference(
    setting_name: str,
    loaded_value: object,
    *,
    secret: bool,
    file_path: Path | None = None,
) -> str:
    """
    Describe how the configuration file's value for a setting differs from the loaded one.

    `file_path` must be the file that the running configuration was loaded from.
    """
    file_error: Exception
    try:
        FILE_VALUES: Final[Mapping[str, object]] = flatten_settings(
            _snapshot_of(SettingsDocument.load(file_path))
        )
    except (
        SettingsValidationError,
        SettingsFileNotFoundError,
        InvalidSettingsFileError,
        OSError,
    ) as file_error:
        return (
            "\n\n:warning: The configuration file has been edited since TeX-Bot last "
            "loaded it, but cannot be loaded as it currently stands:\n"
            f"```\n{file_error}\n```"
        )

    FILE_VALUE: Final[object] = FILE_VALUES.get(setting_name)

    if loaded_value == FILE_VALUE:
        return (
            "\n\n:information_source: The configuration file has been edited since "
            "TeX-Bot last loaded it, though not this setting. "
            "Run `/config reload` to apply those edits."
        )

    if secret:
        return (
            "\n\n:warning: The configuration file holds a different value for this "
            "setting, which TeX-Bot has not loaded. "
            "Run `/config reload` to apply that edit."
        )

    return (
        f"\n\n:warning: The configuration file has been edited since TeX-Bot last "
        f"loaded it:\n"
        f"- last loaded: {format_setting_value(loaded_value, secret=secret)}\n"
        f"- within the file: {format_setting_value(FILE_VALUE, secret=secret)}\n"
        f"Run `/config reload` to apply that edit."
    )


def _read_unchanged_file(loaded_document: SettingsDocument | None) -> SettingsDocument:
    document: SettingsDocument = SettingsDocument.load(
        None if loaded_document is None else loaded_document.file_path
    )

    if loaded_document is not None and document.dump() != loaded_document.dump():
        raise SettingsFileChangedError

    return document


def validated_document_with_setting_set(
    setting_name: str, value: object, loaded_document: SettingsDocument | None = None
) -> SettingsDocument:
    """
    Return the configuration file, holding the given value for the given setting.

    Refused if the file has been edited by hand since it was loaded. Nothing is written.
    """
    KEY_PATH: Final[Sequence[str]] = _key_path_of(setting_name)

    document: SettingsDocument = _read_unchanged_file(loaded_document)
    document.set_value(KEY_PATH, value)

    return _validated(document)


def validated_document_with_setting_removed(
    setting_name: str, loaded_document: SettingsDocument | None = None
) -> SettingsDocument | None:
    """
    Return the configuration file, no longer holding the given setting.

    Returns `None` if the setting was not in the file. Refused if the file has been edited
    by hand since it was loaded. Nothing is written.
    """
    KEY_PATH: Final[Sequence[str]] = _key_path_of(setting_name)
    REQUIRED_BY_OPTIONAL_SECTION: Final[str | None] = setting_metadata(
        setting_name
    ).required_by_optional_section

    document: SettingsDocument = _read_unchanged_file(loaded_document)
    if not document.unset_value(KEY_PATH):
        return None

    if REQUIRED_BY_OPTIONAL_SECTION is not None:
        document.unset_value(REQUIRED_BY_OPTIONAL_SECTION.split(SETTING_NAME_SEPARATOR))

    return _validated(document)


def setting_metadata(setting_name: str) -> ConfigSettingMetadata:
    """Return the metadata describing the given setting."""
    SETTINGS_METADATA: Final[Mapping[str, ConfigSettingMetadata]] = get_settings_metadata()

    if setting_name not in SETTINGS_METADATA:
        raise UnknownSettingError(setting_name)

    return SETTINGS_METADATA[setting_name]
