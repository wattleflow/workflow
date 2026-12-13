# Module name: dictionaries.py
# Author: (wattleflow@outlook.com)
# Copyright: © 2022–2026 WattleFlow. All rights reserved.
# License: Apache 2 Licence


"""Attribute-style access over nested dictionaries.

Values are copied by reference and stay mutable; not a MappingProxyType.
"""

# --------------------------------------------------------------------------- #
# region Imports                                                              #
# --------------------------------------------------------------------------- #

from __future__ import annotations

# --------------------------------------------------------------------------- #
# endregion Imports                                                           #
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# region Dictionaries                                                         #
# --------------------------------------------------------------------------- #


class AttributeDict:
    def __init__(self, dictionary):
        for key, value in dictionary.items():
            self.__dict__[key] = AttributeDict(value) if isinstance(value, dict) else value


class Dictionary:
    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            self.__dict__[key] = Dictionary(**value) if isinstance(value, dict) else value


# --------------------------------------------------------------------------- #
# endregion Dictionaries                                                      #
# --------------------------------------------------------------------------- #

__all__ = ["AttributeDict", "Dictionary"]
