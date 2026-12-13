# Module name: concrete/config.py
# Author: (wattleflow@outlook.com)
# Copyright: © 2022–2026 WattleFlow. All rights reserved.
# License: Apache 2 Licence


# --------------------------------------------------------------------------- #
# region Imports                                                              #
# --------------------------------------------------------------------------- #

from __future__ import annotations

__all__ = ["Config", "JSONConfig", "ResourceConfig"]

import json
from collections.abc import Mapping
from functools import cache
from importlib.resources import as_file, files
from importlib.util import find_spec
from pathlib import Path
from types import MappingProxyType
from abc import abstractmethod
from typing import final, Any, ClassVar
from wattleflow.concrete.base import Wattleflow
from wattleflow.core import IConfig
from wattleflow.enums.event import Event
from wattleflow.audit.exception import AuditException
from wattleflow.helpers.validation import SchemaValidator

# --------------------------------------------------------------------------- #
# endregion Imports                                                           #
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# region Types                                                                #
# --------------------------------------------------------------------------- #


_MISSING: Any = object()

# --------------------------------------------------------------------------- #
# region Classes                                                              #
# --------------------------------------------------------------------------- #


class Config(Wattleflow, IConfig):
    """Format-independent lookup; the serialisation format is the only variant."""

    FORMAT: ClassVar[str] = ""
    ENCODING: ClassVar[str | None] = None
    ERRORS: ClassVar[tuple[type[Exception], ...]] = ()

    __slots__ = (
        "_config_file",
        "_key_filename",
        "_data",
    )

    def __init__(
        self,
        config_file: str | Path,
        **kwargs,
    ):

        super().__init__(**kwargs)

        path = Path(config_file)
        if path.exists() is False:
            self.error(
                msg=Event.Constructor,
                error=f"{self}: invalid or missing `config_path` {config_file}!",
                config_file=config_file,
            )

            raise AuditException(
                caller=self,
                error=f"{self}: invalid or missing `config_path` {config_file}!",
                config_file=config_file,
            )

        self._config_file: Path = path
        self._key_filename: str | None = None
        self._data = None
        self._load_settings()

    @property
    def config_file(self) -> Path:
        return self._config_file

    def find(self, *keys: str, default: Any = None) -> Any:
        result = self._data
        try:
            for key in keys:
                result = result[key]  # type: ignore
            return result
        except (KeyError, IndexError, TypeError) as e:
            self.warning(msg=Event.Find, missing=".".join(map(str, keys)), kind=type(e).__name__)
            return default

    def get(self, section: str, key: str, name=None, default=None) -> dict | str | list:
        def find_root(branch, name):
            if branch is None:
                return _MISSING

            if name is None:
                return branch

            if isinstance(branch, dict):
                return branch[name] if name in branch else _MISSING

            if isinstance(branch, list):
                for item in branch:
                    if isinstance(item, dict):
                        if name in item:
                            return item[name]
                    elif name == item:
                        return item
                return _MISSING

            if isinstance(branch, str):
                return branch if name in branch else _MISSING

            return _MISSING

        caller = type(self).__name__
        root = find_root(self._data, section)
        if root is _MISSING:
            if default is not None:
                return default
            raise ValueError(f"{caller}:[root] not found. [{section}, {key}, {name}]")

        branch = find_root(root, key)
        if branch is _MISSING:
            return root

        found = find_root(branch, name)
        if found is _MISSING:
            if name is not None:
                if default is not None:
                    return default
                raise ValueError(f"{caller}:[name] not found. [{section}, {key}, {name}]")
            return branch

        return found

    def __repr__(self) -> str:
        name = getattr(self, "name", type(self).__name__)
        config_file = getattr(self, "config_file", "unknown")
        return f"{name}:{config_file}"

    @abstractmethod
    def _parse(self, text: str) -> Any: ...

    def _load_settings(self):
        caller = type(self).__name__
        failure = None
        try:
            self._data = self._parse(self._config_file.read_text(encoding=self.ENCODING))

            try:
                schema = {
                    "type": "object",
                    "properties": {"debug": {"type": "boolean"}},
                }
                SchemaValidator.validate(instance=self._data, schema=schema)
            except Exception as e:
                self.error(
                    msg=Event.Configure,
                    reason=f"{caller}._load_settings",
                    error=f"{caller}.validate error: {type(e).__name__}",
                )

        except FileNotFoundError as e:
            self.debug(
                msg=Event.Configure,
                step=Event.Failed,
                target="file",
                error=type(e).__name__,
            )
            failure = FileNotFoundError(f"Configuration file not found: {self.config_file} (FileNotFoundError)")
        except self.ERRORS as e:
            self.debug(
                msg=Event.Configure,
                step=Event.Failed,
                target=self.FORMAT,
                error=type(e).__name__,
            )
            failure = ValueError(f"Invalid {self.FORMAT} file: {self.config_file}. Error: {type(e).__name__}")
        if failure is not None:
            raise failure

    @classmethod
    def flatten_config(cls, config: dict, parent_key: str = "", sep: str = "_") -> dict:
        items = {}

        for key, value in config.items():
            new_key = f"{parent_key}{sep}{key}" if parent_key else key

            if isinstance(value, dict):
                items.update(cls.flatten_config(value, new_key, sep=sep))
            else:
                items[new_key] = value

        return items

    @staticmethod
    def find_name(config: list, value: str, key: str = "name") -> Any:
        if isinstance(config, dict):
            return config.get(value, None)

        if not isinstance(config, list):
            return {}

        for item in config:
            if not isinstance(item, dict):
                raise ValueError("Unexpected item type in a list!")
            found = item.get(key, None)
            if found and found == value:
                return item

        return {}


@final
class JSONConfig(Config):
    FORMAT = "JSON"
    ENCODING = "utf-8"
    ERRORS = (json.JSONDecodeError, UnicodeDecodeError)

    __slots__ = ()

    def _parse(self, text: str) -> Any:
        return json.loads(text)


class ResourceConfig(Wattleflow, IConfig):
    """Template settings overridden by the caller's settings."""

    ROOT: ClassVar[str] = "wattleflow.resources"
    FILENAME: ClassVar[str] = "default.json"
    FORMATTERS: ClassVar[str] = "helpers.formatters"
    CONVERTERS: ClassVar[str] = "helpers.converters"

    __slots__ = ("template", "defaults", "settings")

    def __init__(self, template: str, overrides: Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.template = template
        self.defaults: Mapping[str, Any] = self._load(template)
        self.settings: dict[str, Any] = {**self.defaults, **dict(overrides or {})}

    @classmethod
    def formatter(cls, name: str, overrides: Mapping[str, Any] | None = None) -> ResourceConfig:
        return cls(f"{cls.FORMATTERS}.{name}", overrides)

    @classmethod
    def converter(cls, name: str, overrides: Mapping[str, Any] | None = None) -> ResourceConfig:
        return cls(f"{cls.CONVERTERS}.{name}", overrides)

    @classmethod
    @cache
    def _load(cls, template: str) -> Mapping[str, Any]:
        package = f"{cls.ROOT}.{template}"
        try:
            resource = files(package) / cls.FILENAME
        except NotADirectoryError:
            # Python < 3.13: a namespace package whose __path__ holds a
            # setuptools editable placeholder ("__editable__...__path_hook__")
            # breaks importlib.resources; fall back to the real directories.
            resource = cls._locate(package)
        with as_file(resource) as path:
            return MappingProxyType(dict(JSONConfig(path).find()))

    @classmethod
    def _locate(cls, package: str) -> Path:
        spec = find_spec(package)
        for location in dict.fromkeys(getattr(spec, "submodule_search_locations", None) or ()):
            candidate = Path(location) / cls.FILENAME
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(f"{package}: {cls.FILENAME} not found")

    def find(self, *keys: str, default: Any = None) -> Any:
        node: Any = self.settings
        for key in keys:
            if not isinstance(node, Mapping) or key not in node:
                return default
            node = node[key]
        return node

    def __getitem__(self, key: str) -> Any:
        if key not in self.settings:
            raise ValueError(f"template {self.template} lacks the setting '{key}'")
        return self.settings[key]

    def unknown(self, keys: Mapping[str, Any] | None) -> list[str]:
        """Keys the template does not define."""
        return sorted(k for k in (keys or {}) if k not in self.defaults)


# --------------------------------------------------------------------------- #
# endregion Classes                                                           #
# --------------------------------------------------------------------------- #
