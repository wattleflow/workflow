# Module name: concrete/blackboard.py
# Author: (wattleflow@outlook.com)
# Copyright: © 2022–2026 WattleFlow. All rights reserved.
# License: Apache 2 Licence


# --------------------------------------------------------------------------- #
# region Imports                                                              #
# --------------------------------------------------------------------------- #

from __future__ import annotations

__all__ = ["BlackboardAction", "BlackboardState", "GenericBlackboard", "TRANSITIONS"]

from typing import ClassVar
from abc import ABC, abstractmethod
from enum import Enum
from types import MappingProxyType
from typing import (
    Any,
    Generic,
)
from collections.abc import Mapping
from wattleflow.core import (
    IBlackboard,
    IPipeline,
    IProcessor,
    IRepository,
    ITarget,
    IWattleflow,
)
from wattleflow.core.transactional import Item
from wattleflow.concrete.base import Wattleflow
from wattleflow.concrete.exception import BlackboardException
from wattleflow.concrete.state_machine import StateMachine
from wattleflow.concrete.strategy import StrategyCreate
from wattleflow.enums.event import Event
from wattleflow.decorators.preset import PresetDecorator


# --------------------------------------------------------------------------- #
# endregion Imports                                                           #
# --------------------------------------------------------------------------- #

Repositories = list[IRepository]

# --------------------------------------------------------------------------- #
# region State                                                                #
# --------------------------------------------------------------------------- #


class BlackboardState(str, Enum):
    IDLE = "idle"
    READY = "ready"
    DIRTY = "dirty"
    FAILED = "failed"
    CLEARED = "cleared"


class BlackboardAction(str, Enum):
    REGISTER = "register"
    WRITE = "write"
    FLUSH = "flush"
    LOAD = "load"
    FAIL = "fail"
    CLEAR = "clear"


TRANSITIONS = {
    (BlackboardState.IDLE, BlackboardAction.REGISTER): BlackboardState.READY,
    (BlackboardState.IDLE, BlackboardAction.LOAD): BlackboardState.READY,
    (BlackboardState.READY, BlackboardAction.REGISTER): BlackboardState.READY,
    (BlackboardState.READY, BlackboardAction.WRITE): BlackboardState.DIRTY,
    (BlackboardState.READY, BlackboardAction.FLUSH): BlackboardState.READY,
    (BlackboardState.DIRTY, BlackboardAction.WRITE): BlackboardState.DIRTY,
    (BlackboardState.DIRTY, BlackboardAction.FLUSH): BlackboardState.READY,
    (BlackboardState.FAILED, BlackboardAction.LOAD): BlackboardState.READY,
    (BlackboardState.IDLE, BlackboardAction.FAIL): BlackboardState.FAILED,
    (BlackboardState.READY, BlackboardAction.FAIL): BlackboardState.FAILED,
    (BlackboardState.DIRTY, BlackboardAction.FAIL): BlackboardState.FAILED,
    (BlackboardState.IDLE, BlackboardAction.CLEAR): BlackboardState.CLEARED,
    (BlackboardState.READY, BlackboardAction.CLEAR): BlackboardState.CLEARED,
    (BlackboardState.DIRTY, BlackboardAction.CLEAR): BlackboardState.CLEARED,
    (BlackboardState.FAILED, BlackboardAction.CLEAR): BlackboardState.CLEARED,
}


# --------------------------------------------------------------------------- #
# endregion State                                                             #
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# region Blackboards                                                           #
# --------------------------------------------------------------------------- #


class GenericBlackboard(Wattleflow, IBlackboard, Generic[Item], ABC):
    __slots__ = (
        "_canvas",
        "_fsm",
        "_preset",
        "_repositories",
        "_strategy_create",
    )

    ALLOWED: ClassVar[list[str]] = ["defer_flush"]

    # region Private
    def __init__(
        self,
        strategy_create: StrategyCreate,
        canvas: Item,
        **kwargs,
    ):
        if not isinstance(strategy_create, StrategyCreate):
            raise BlackboardException(
                caller=type(self),
                error="Expected StrategyCreate. Found %s" % type(strategy_create),
            )

        if "defer_flush" not in kwargs:
            kwargs["defer_flush"] = True

        super().__init__(**kwargs)
        self._preset: PresetDecorator = PresetDecorator(self, **kwargs)

        self.debug(
            msg=Event.Constructor,
            step=Event.Started,
            strategy_create=strategy_create,
            kwargs=kwargs,
        )

        self._strategy_create = strategy_create
        self._canvas: Item = canvas
        self._repositories: Repositories = []
        self._fsm: StateMachine = StateMachine(
            TRANSITIONS,
            BlackboardState.IDLE,
            name=type(self).__name__,
        )

        self.debug(msg=Event.Constructor, step=Event.Completed)

    def __del__(self):
        try:
            object.__getattribute__(self, "_preset")
        except AttributeError:
            return
        try:
            self.debug(msg=Event.Delete, step=Event.Started)
            self.clear()
            self._strategy_create = None
            self._preset = None
            self.debug(msg=Event.Delete, step=Event.Completed)
        except Exception as e:
            reason = "Destructor %s error: %s" % (self.__class__.__name__, type(e).__name__)
            try:
                self.error(msg=Event.Delete, reason=reason)
            except Exception:
                pass

    def __getattr__(self, name: str) -> Any:
        try:
            preset: PresetDecorator | None = object.__getattribute__(self, "_preset")
        except AttributeError:
            preset = None
        if preset is None:
            raise AttributeError(name)
        return preset.__getattr__(name)

    def __len__(self) -> int:
        return self.count

    def __repr__(self) -> str:
        name = self.name or self.__class__.__name__
        level = self.levelname or ""
        repos = self._repositories or "[0]"
        count = self.count or 0
        return f"{name}:{count}:{repos}:[{level}]"

    # endregion Private

    # region Property
    @property
    def canvas(self) -> Mapping[str, Item]:
        """Read-only view of the canvas: a mapping from identifier to item.

        A specialisation that keeps a single item overrides this property and
        answers with a one-entry (or empty) mapping.
        """
        return MappingProxyType(self._canvas)

    @property
    def state(self) -> BlackboardState:
        return self._fsm.state

    @property
    @abstractmethod
    def count(self) -> int: ...

    @property
    def repositories(self) -> Repositories:
        return list(self._repositories)

    # endregion Properties

    # region Public
    def register(self, repository: IRepository) -> None:
        self.debug(msg=Event.Register, step=Event.Started, repository=repository)
        if not isinstance(repository, IRepository):
            raise BlackboardException(
                caller=self, error="Expected IRepository. Found %s" % type(repository)
            )

        if repository in self._repositories:
            self.warning(
                msg=Event.Register,
                repository=repository,
                error="Repository already registered!",
            )
            return

        self._transition(BlackboardAction.REGISTER)
        self._repositories.append(repository)
        self._registered(repository)
        self.debug(msg=Event.Register, step=Event.Completed, added=repository)

    # endregion Public

    # region Protected
    def _transition(self, action: BlackboardAction) -> None:
        """Apply `action`; a transition the table does not allow is refused.

        Used for REGISTER, WRITE, FLUSH and LOAD: a call the automaton rejects
        must not change the canvas, so the caller transitions first.
        """
        if not self._fsm.can(action):
            raise BlackboardException(
                self,
                error=f"{action.name} is not allowed in state {self._fsm.state.name}.",
            )
        self._fsm.apply(action)

    def _try_transition(self, action: BlackboardAction) -> bool:
        """Apply `action` when allowed and answer whether it was; never raises.

        Used for FAIL and CLEAR, which must stay safe to repeat and to call
        from a destructor.
        """
        if not self._fsm.can(action):
            return False
        self._fsm.apply(action)
        return True

    def _registered(self, repository: IRepository) -> None:
        """Hook after a repository is attached and REGISTER is applied."""

    # endregion Protected

    # region Abstract
    @abstractmethod
    def clear(self): ...

    @abstractmethod
    def create(self, caller: IProcessor, **kwargs) -> Item: ...

    @abstractmethod
    def delete(self, identifier: str, **kwargs) -> None: ...

    @abstractmethod
    def flush(self, caller: IWattleflow, **kwargs) -> bool:
        """Broadcast the canvas to every repository and empty it.

        True only when the canvas held at least one document and every
        repository confirmed every document; False otherwise (including an
        empty canvas). The processor reads this outcome.
        """

    @abstractmethod
    def read(self, identifier: str, **kwargs) -> Item: ...

    @abstractmethod
    def write(self, pipeline: IPipeline, facade: ITarget, **kwargs: Any) -> Any: ...

    # endregion Abstract


# --------------------------------------------------------------------------- #
# endregion Blackboards                                                        #
# --------------------------------------------------------------------------- #
