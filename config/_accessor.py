"""
Runtime access to the validated deployment configuration.

A reload replaces the whole snapshot at once, so readers never see a half-applied
configuration. A setting that requires a restart keeps its start-up value until then.
"""

from typing import TYPE_CHECKING, override

from pydantic import BaseModel, ValidationError

from exceptions import (
    InvalidSettingsFileError,
    SettingsFileNotFoundError,
    SettingsNotLoadedError,
    SettingsValidationError,
)

from ._document import SettingsDocument
from ._schema import (
    SettingsSchema,
    get_settings_metadata,
    nested_settings_model_of,
    setting_names_within,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from collections.abc import Set as AbstractSet
    from pathlib import Path
    from typing import Final

    from pydantic.fields import FieldInfo

    from ._schema import (
        CommandsSettings,
        CommunityGroupSettings,
        DiscordSettings,
        LoggingSettings,
        RemindersSettings,
    )


__all__: Sequence[str] = ("SettingsAccessor",)


class _LoadedSettings:
    """A validated configuration snapshot, paired with the document it was parsed from."""

    @override
    def __init__(
        self,
        snapshot: SettingsSchema,
        document: SettingsDocument,
        running_snapshot: SettingsSchema,
    ) -> None:
        """Initialise a snapshot paired with the document it was parsed from."""
        self._snapshot: SettingsSchema = snapshot
        self._document: SettingsDocument = document
        self._running_snapshot: SettingsSchema = running_snapshot

    @property
    def snapshot(self) -> SettingsSchema:
        """The validated settings parsed from the document."""
        return self._snapshot

    @property
    def document(self) -> SettingsDocument:
        """The parsed document that the snapshot was loaded from."""
        return self._document

    @property
    def running_snapshot(self) -> SettingsSchema:
        """The snapshot, with each setting that requires a restart at its start-up value."""
        return self._running_snapshot


_MISSING: Final[object] = object()


def flatten_settings(model: BaseModel, prefix: str = "") -> Mapping[str, object]:
    """
    Flatten a settings model into a mapping of colon-separated key paths to values.

    For example, `{"discord": {"bot-token": ...}}` becomes `{"discord:bot-token": ...}`.
    """
    flattened_settings: dict[str, object] = {}

    field_name: str
    field: FieldInfo
    for field_name, field in type(model).model_fields.items():
        value: object = getattr(model, field_name)
        KEY_PATH: str = f"{prefix}{field_name.replace('_', '-')}"

        if isinstance(value, BaseModel):
            flattened_settings.update(flatten_settings(value, prefix=f"{KEY_PATH}:"))
            continue

        NESTED_MODEL: type[BaseModel] | None = nested_settings_model_of(field)
        if NESTED_MODEL is not None:
            # NOTE: An omitted optional section lists each of its settings as unset.
            flattened_settings.update(
                dict.fromkeys(setting_names_within(NESTED_MODEL, prefix=f"{KEY_PATH}:"))
            )
            continue

        flattened_settings[KEY_PATH] = value

    return flattened_settings


def _setting_section(model: BaseModel, field_name: str) -> BaseModel:
    SECTION: Final[object] = getattr(model, field_name)

    if not isinstance(SECTION, BaseModel):
        NOT_A_SECTION_MESSAGE: Final[str] = (
            f"{field_name!r} does not hold a section of settings, "
            "so a setting cannot be found within it."
        )
        raise TypeError(NOT_A_SECTION_MESSAGE)

    return SECTION


def _setting_value(model: BaseModel, field_names: Sequence[str]) -> object:
    if len(field_names) == 1:
        return getattr(model, field_names[0])

    return _setting_value(_setting_section(model, field_names[0]), field_names[1:])


def _with_setting_value[T: BaseModel](
    model: T, field_names: Sequence[str], value: object
) -> T:
    if len(field_names) == 1:
        return model.model_copy(update={field_names[0]: value})

    return model.model_copy(
        update={
            field_names[0]: _with_setting_value(
                _setting_section(model, field_names[0]), field_names[1:], value
            )
        }
    )


def _restart_setting_key_paths() -> AbstractSet[str]:
    return {
        key_path
        for key_path, setting_metadata in get_settings_metadata().items()
        if setting_metadata.requires_restart
    }


def _with_start_up_values_of_restart_settings(
    snapshot: SettingsSchema, start_up_snapshot: SettingsSchema
) -> SettingsSchema:
    running_snapshot: SettingsSchema = snapshot

    key_path: str
    for key_path in _restart_setting_key_paths():
        FIELD_NAMES: Sequence[str] = tuple(
            key_part.replace("-", "_") for key_part in key_path.split(":")
        )
        running_snapshot = _with_setting_value(
            running_snapshot, FIELD_NAMES, _setting_value(start_up_snapshot, FIELD_NAMES)
        )

    return running_snapshot


class SettingsAccessor:
    """Provides access to the validated configuration settings."""

    @override
    def __init__(self) -> None:
        """Initialise an accessor holding no configuration until it is first loaded."""
        self._loaded: _LoadedSettings | None = None
        self._start_up_snapshot: SettingsSchema | None = None

    @property
    def is_loaded(self) -> bool:
        """Whether any configuration has been loaded yet."""
        return self._loaded is not None

    @property
    def _current(self) -> _LoadedSettings:
        if self._loaded is None:
            raise SettingsNotLoadedError

        return self._loaded

    @property
    def file_path(self) -> Path:
        """The location of the configuration file that is currently loaded."""
        return self._current.document.file_path

    @property
    def document(self) -> SettingsDocument:
        """The document that the currently-loaded configuration was parsed from."""
        return self._current.document

    def file_has_changed(self) -> bool:
        """
        Whether the configuration file differs from the configuration loaded from it.

        Compared as parsed values, so line endings & comments are ignored. A file that can
        no longer be read counts as changed.
        """
        if self._loaded is None:
            return False

        try:
            return SettingsDocument.load(self.file_path).dump() != self._loaded.document.dump()
        except SettingsFileNotFoundError, InvalidSettingsFileError, OSError:
            return True

    def reload(self, file_path: Path | None = None) -> AbstractSet[str]:
        """
        Load the configuration file, replacing any previously loaded configuration.

        Returns the key paths of the settings that changed (all of them on the first load).
        The loaded configuration is kept if the file cannot be read or is invalid.
        """
        document: SettingsDocument = SettingsDocument.load(file_path)

        validation_error: ValidationError
        try:
            snapshot: SettingsSchema = SettingsSchema.model_validate(document.raw)
        except ValidationError as validation_error:
            raise SettingsValidationError(
                document.format_validation_error(validation_error)
            ) from validation_error

        PREVIOUS_SETTINGS: Final[Mapping[str, object]] = (
            {} if self._loaded is None else flatten_settings(self._loaded.snapshot)
        )
        NEW_SETTINGS: Final[Mapping[str, object]] = flatten_settings(snapshot)

        if self._start_up_snapshot is None:
            self._start_up_snapshot = snapshot

        self._loaded = _LoadedSettings(
            snapshot=snapshot,
            document=document,
            running_snapshot=_with_start_up_values_of_restart_settings(
                snapshot, self._start_up_snapshot
            ),
        )

        return {
            key_path
            for key_path in (PREVIOUS_SETTINGS.keys() | NEW_SETTINGS.keys())
            if PREVIOUS_SETTINGS.get(key_path, _MISSING)
            != NEW_SETTINGS.get(key_path, _MISSING)
        }

    def as_flat_mapping(self) -> Mapping[str, object]:
        """Return every running setting, as a mapping of key paths to values."""
        return flatten_settings(self._current.running_snapshot)

    def as_flat_file_mapping(self) -> Mapping[str, object]:
        """Return every setting as last read from the file, even those awaiting a restart."""
        return flatten_settings(self._current.snapshot)

    @property
    def values_awaiting_restart(self) -> Mapping[str, object]:
        """Every setting whose file value will not take effect until TeX-Bot is restarted."""
        RUNNING_SETTINGS: Final[Mapping[str, object]] = self.as_flat_mapping()

        return {
            key_path: file_value
            for key_path, file_value in self.as_flat_file_mapping().items()
            if file_value != RUNNING_SETTINGS.get(key_path, _MISSING)
        }

    @property
    def logging(self) -> LoggingSettings:
        """Settings controlling every logging destination TeX-Bot can write to."""
        return self._current.running_snapshot.logging

    @property
    def discord(self) -> DiscordSettings:
        """Settings describing how TeX-Bot connects to Discord."""
        return self._current.running_snapshot.discord

    @property
    def community_group(self) -> CommunityGroupSettings:
        """Settings describing the community group that TeX-Bot is deployed for."""
        return self._current.running_snapshot.community_group

    @property
    def commands(self) -> CommandsSettings:
        """Settings controlling the behaviour of TeX-Bot's individual commands."""
        return self._current.running_snapshot.commands

    @property
    def reminders(self) -> RemindersSettings:
        """Settings controlling every kind of reminder that TeX-Bot can send."""
        return self._current.running_snapshot.reminders

    @property
    def auto_add_committee_to_threads(self) -> bool:
        """Whether committee members are automatically added to newly created threads."""
        return self._current.running_snapshot.auto_add_committee_to_threads
