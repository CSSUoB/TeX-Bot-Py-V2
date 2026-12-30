"""Reading, writing & error-reporting for the raw deployment configuration file."""

import io
import logging
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, override

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

from exceptions import InvalidSettingsFileError, SettingsFileNotFoundError

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from logging import Logger
    from typing import Final, Self

    from pydantic import ValidationError


__all__: Sequence[str] = (
    "SETTINGS_FILE_PATH_ENVIRONMENT_VARIABLE_NAME",
    "SettingsDocument",
    "get_settings_file_path",
)


logger: Final[Logger] = logging.getLogger("TeX-Bot")

PROJECT_ROOT: Final[Path] = Path(__file__).parent.parent.resolve()

DEFAULT_SETTINGS_FILE_NAME: Final[str] = "tex-bot-deployment.yaml"

SETTINGS_FILE_PATH_ENVIRONMENT_VARIABLE_NAME: Final[str] = "TEX_BOT_CONFIG_PATH"


def get_settings_file_path() -> Path:
    """
    Locate the deployment configuration file.

    Uses the `TEX_BOT_CONFIG_PATH` environment variable if set, otherwise
    `tex-bot-deployment.yaml` in the project root.
    """
    RAW_SETTINGS_FILE_PATH: Final[str | None] = os.getenv(
        SETTINGS_FILE_PATH_ENVIRONMENT_VARIABLE_NAME
    )

    if RAW_SETTINGS_FILE_PATH:
        settings_file_path: Path = Path(RAW_SETTINGS_FILE_PATH).expanduser()
        if not settings_file_path.is_file():
            SETTINGS_FILE_FROM_ENVIRONMENT_NOT_FOUND_MESSAGE: str = (
                f"The path given by the "
                f"{SETTINGS_FILE_PATH_ENVIRONMENT_VARIABLE_NAME} environment variable "
                f"does not refer to an existing file: {str(settings_file_path)!r}."
            )
            raise SettingsFileNotFoundError(SETTINGS_FILE_FROM_ENVIRONMENT_NOT_FOUND_MESSAGE)

        return settings_file_path.resolve()

    default_settings_file_path: Path = PROJECT_ROOT / DEFAULT_SETTINGS_FILE_NAME
    if not default_settings_file_path.is_file():
        NO_SETTINGS_FILE_MESSAGE: str = (
            f"No configuration file was found. Create a {DEFAULT_SETTINGS_FILE_NAME!r} file "
            f"within {str(PROJECT_ROOT)!r}, or set the "
            f"{SETTINGS_FILE_PATH_ENVIRONMENT_VARIABLE_NAME} environment variable "
            f"to the location of your configuration file."
        )
        raise SettingsFileNotFoundError(NO_SETTINGS_FILE_MESSAGE)

    return default_settings_file_path.resolve()


def _create_yaml_parser() -> YAML:
    yaml_parser: YAML = YAML()  # NOTE: Defaults to round-trip mode
    yaml_parser.preserve_quotes = True
    yaml_parser.width = 4096  # NOTE: Stops long values being re-wrapped when written back

    return yaml_parser


def _without_comments(node: object) -> object:
    if isinstance(node, dict):
        return {key: _without_comments(value) for key, value in node.items()}

    if isinstance(node, list):
        return [_without_comments(value) for value in node]

    return node


class SettingsDocument:
    """A single deployment configuration file, held as a parsed document."""

    @override
    def __init__(self, file_path: Path, raw: CommentedMap) -> None:
        """Initialise a configuration document already parsed from the given file path."""
        self._file_path: Path = file_path
        self._raw: CommentedMap = raw

    @classmethod
    def load(cls, file_path: Path | None = None) -> Self:
        """Locate & parse the deployment configuration file."""
        RESOLVED_FILE_PATH: Final[Path] = (
            get_settings_file_path() if file_path is None else file_path
        )

        if not RESOLVED_FILE_PATH.is_file():
            EXPLICIT_SETTINGS_FILE_NOT_FOUND_MESSAGE: str = (
                f"No configuration file exists at {str(RESOLVED_FILE_PATH)!r}."
            )
            raise SettingsFileNotFoundError(EXPLICIT_SETTINGS_FILE_NOT_FOUND_MESSAGE)

        unicode_decode_error: UnicodeDecodeError
        try:
            raw_file_contents: str = RESOLVED_FILE_PATH.read_text(encoding="utf-8")
        except UnicodeDecodeError as unicode_decode_error:
            NOT_UTF_8_MESSAGE: Final[str] = (
                f"{RESOLVED_FILE_PATH.name} must be saved as UTF-8 text, "
                f"but could not be read as UTF-8: {unicode_decode_error}"
            )
            raise InvalidSettingsFileError(NOT_UTF_8_MESSAGE) from unicode_decode_error

        yaml_parse_error: YAMLError
        try:
            raw: object = _create_yaml_parser().load(raw_file_contents)
        except YAMLError as yaml_parse_error:
            INVALID_YAML_MESSAGE: str = (
                f"{RESOLVED_FILE_PATH.name} is not a valid YAML file: {yaml_parse_error}"
            )
            raise InvalidSettingsFileError(INVALID_YAML_MESSAGE) from yaml_parse_error

        if raw is None:
            EMPTY_SETTINGS_FILE_MESSAGE: str = f"{RESOLVED_FILE_PATH.name} is empty."
            raise InvalidSettingsFileError(EMPTY_SETTINGS_FILE_MESSAGE)

        if not isinstance(raw, CommentedMap):  # NOTE: `line_number_of()` needs its `lc` data
            NOT_A_MAPPING_MESSAGE: str = (
                f"{RESOLVED_FILE_PATH.name} must contain a mapping of configuration "
                f"settings at its top level, but contains "
                f"{type(raw).__name__} instead."
            )
            raise InvalidSettingsFileError(NOT_A_MAPPING_MESSAGE)

        return cls(file_path=RESOLVED_FILE_PATH, raw=raw)

    @property
    def file_path(self) -> Path:
        """The location of the file this document was parsed from."""
        return self._file_path

    @property
    def raw(self) -> CommentedMap:
        """The parsed document; changes to it are only saved by `write()`."""
        return self._raw

    def contains(self, key_path: Sequence[str]) -> bool:
        """Whether the given sequence of keys is written within this document."""
        node: object = self._raw

        key: str
        for key in key_path:
            if not isinstance(node, dict) or key not in node:
                return False

            node = node[key]

        return True

    def set_value(self, key_path: Sequence[str], value: object) -> None:
        """Set the given value at the given sequence of keys, creating any absent sections."""
        if not key_path:
            EMPTY_KEY_PATH_MESSAGE: str = "A setting to change must be named."
            raise ValueError(EMPTY_KEY_PATH_MESSAGE)

        node: CommentedMap = self._raw

        key: str
        for key in key_path[:-1]:
            if node.get(key) is None:  # NOTE: An empty section reads as null
                node[key] = CommentedMap()

            child_node: object = node[key]
            if not isinstance(child_node, CommentedMap):
                NOT_A_SECTION_MESSAGE: str = (
                    f"{self._file_path.name} cannot hold the setting "
                    f"{':'.join(key_path)!r}, because {key!r} is not a section."
                )
                raise InvalidSettingsFileError(NOT_A_SECTION_MESSAGE)

            node = child_node

        node[key_path[-1]] = value

    def unset_value(self, key_path: Sequence[str]) -> bool:
        """
        Remove the given sequence of keys, returning whether they were in the document.

        Any section left empty is kept, because a section may be required even when empty.
        """
        if not self.contains(key_path):
            return False

        node: object = self._raw

        key: str
        for key in key_path[:-1]:
            if TYPE_CHECKING:
                assert isinstance(node, dict)

            node = node[key]

        if TYPE_CHECKING:
            assert isinstance(node, dict)

        del node[key_path[-1]]

        return True

    def dump(self) -> str:
        """
        Serialise this document back into YAML, without its comments.

        Comments are dropped because, once settings are added or removed, they would end up
        beside the wrong setting.
        """
        output_buffer: io.StringIO = io.StringIO()
        _create_yaml_parser().dump(_without_comments(self._raw), output_buffer)

        return output_buffer.getvalue()

    def _permissions_of_existing_file(self) -> int | None:
        stat_error: OSError
        try:
            return stat.S_IMODE(self._file_path.stat().st_mode)
        except OSError as stat_error:
            logger.debug(
                "Could not read the permissions of %s (%s); "
                "the file will be written with the permissions a new file is given.",
                self._file_path,
                stat_error.strerror or stat_error,
            )
            return None

    @classmethod
    def _write_privately(cls, file_path: Path, contents: str) -> None:
        """Write the given file readable only by its owner, as it holds secrets."""
        file_descriptor: int = os.open(file_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)

        opened_file: io.TextIOWrapper
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as opened_file:
            opened_file.write(contents)

    def write(self) -> None:
        """
        Save this document to disk, atomically where the filesystem allows it.

        Falls back to writing in place when the file cannot be replaced, such as a file
        mounted on its own into a container. Keeps the existing file's permissions, and
        writes nothing if the result would not read back as the same settings.
        """
        NEW_FILE_CONTENTS: Final[str] = self.dump()

        self._ensure_reads_back_unchanged(NEW_FILE_CONTENTS)

        EXISTING_FILE_PERMISSIONS: Final[int | None] = self._permissions_of_existing_file()

        temporary_file_path: Path = self._file_path.with_name(
            f"{self._file_path.name}.{os.getpid()}.tmp"
        )

        try:
            self._write_privately(temporary_file_path, NEW_FILE_CONTENTS)

            if EXISTING_FILE_PERMISSIONS is not None:
                temporary_file_path.chmod(EXISTING_FILE_PERMISSIONS)

            replace_error: OSError
            try:
                os.replace(temporary_file_path, self._file_path)  # noqa: PTH105
            except OSError as replace_error:
                logger.debug(
                    (
                        "Could not atomically replace %s (%s); "
                        "falling back to writing it in place."
                    ),
                    self._file_path,
                    replace_error.strerror or replace_error,
                )
                self._file_path.write_text(NEW_FILE_CONTENTS, encoding="utf-8")
        finally:
            temporary_file_path.unlink(missing_ok=True)

    def _ensure_reads_back_unchanged(self, new_file_contents: str) -> None:
        UNSAFE_TO_WRITE_MESSAGE: Final[str] = (
            f"{self._file_path.name} was not changed, because the rewritten file would not "
            "read back as the settings it should hold. "
            "Make this change by editing the file by hand instead."
        )

        yaml_parse_error: YAMLError
        try:
            READ_BACK_CONTENTS: Final[object] = _create_yaml_parser().load(new_file_contents)
        except YAMLError as yaml_parse_error:
            raise InvalidSettingsFileError(UNSAFE_TO_WRITE_MESSAGE) from yaml_parse_error

        if self._raw != READ_BACK_CONTENTS:
            raise InvalidSettingsFileError(UNSAFE_TO_WRITE_MESSAGE)

    def line_number_of(self, key_path: Sequence[str | int]) -> int | None:
        """
        Return the line within the file that the given sequence of keys refers to.

        Falls back to the line of the deepest key that could be found.
        """
        node: object = self._raw
        deepest_known_line_number: int | None = None

        key: str | int
        for key in key_path:
            RESOLVED_KEY: tuple[int, object] | None = self._resolved_key(node, key)
            if RESOLVED_KEY is None:
                break

            deepest_known_line_number, node = RESOLVED_KEY

        return deepest_known_line_number

    @classmethod
    def _resolved_key(cls, node: object, key: str | int) -> tuple[int, object] | None:
        """Resolve one key of a key path, returning its line & the value held at it."""
        if getattr(node, "lc", None) is None:  # NOTE: A node added since parsing has no line
            return None

        key_position: object
        child_node: object

        if isinstance(node, dict):
            if key not in node:
                return None

            try:
                key_position = node.lc.key(key)  # type: ignore[attr-defined]
            except KeyError:
                return None

            child_node = node[key]

        elif isinstance(node, list) and isinstance(key, int) and 0 <= key < len(node):
            try:
                key_position = node.lc.item(key)  # type: ignore[attr-defined]
            except KeyError, IndexError:
                return None

            child_node = node[key]

        else:
            return None

        if not isinstance(key_position, tuple):
            return None

        return (int(key_position[0]) + 1, child_node)

    def _format_single_error(self, key_path: Sequence[str | int], message: str) -> str:
        LINE_NUMBER: Final[int | None] = self.line_number_of(key_path)

        LOCATION: Final[str] = (
            f"{self._file_path.name}:{LINE_NUMBER}"
            if LINE_NUMBER is not None
            else self._file_path.name
        )
        SETTING_NAME: Final[str] = (
            ":".join(str(key) for key in key_path) if key_path else "(whole file)"
        )

        return f"{LOCATION}  {SETTING_NAME}\n    {message}"

    def format_validation_error(self, validation_error: ValidationError) -> str:
        """
        Render a validation failure into a message suitable for a human to act upon.

        Each error names its line in the file. The invalid values are left out, so that
        secrets cannot leak into logs or Discord.
        """
        formatted_errors: Iterator[str] = (
            self._format_single_error(
                key_path=single_error["loc"], message=single_error["msg"]
            )
            for single_error in validation_error.errors(include_input=False, include_url=False)
        )

        return "\n".join(formatted_errors)
