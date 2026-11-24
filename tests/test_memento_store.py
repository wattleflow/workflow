# Module name: tests/test_memento_store.py
# SyRS-MST-memento-store : the memento stores. MemoryMementoStore keeps snapshots in the process,
# FileMementoStore writes one JSON file per key, atomically, so the same path resumes a restarted run.
#
# Run from `workflow/`:
#   PYTHONPATH=src:../core/src python -m unittest tests.test_memento_store -v
import json
import os
import tempfile
import traceback
import unittest
from pathlib import Path
from contextlib import ExitStack, nullcontext
from unittest import mock

from wattleflow.concrete.memento import GenericMemento
from wattleflow.concrete.memento_store import (
    FileMementoStore,
    MementoStoreException,
    MemoryMementoStore,
)
from wattleflow.concrete.processor import ProcessorState
from wattleflow.enums.event import Event

LEVELS = ("debug", "info", "warning", "error", "critical", "fatal", "exception")


class Recorder:
    """Captures every audit record a store writes, with its level (UC16)."""

    def __init__(self, store) -> None:
        self.records: list[tuple[str, dict]] = []
        self._stack = ExitStack()
        self._patchers = [
            mock.patch.object(type(store), level, autospec=True, side_effect=self._capture(level))
            for level in LEVELS
        ]

    def __enter__(self) -> "Recorder":
        for patcher in self._patchers:
            self._stack.enter_context(patcher)
        return self

    def __exit__(self, *exc_info) -> None:
        self._stack.close()

    def _capture(self, level: str):
        def capture(_self, *args, **kwargs):
            self.records.append((level, kwargs))

        return capture

    def steps(self) -> list:
        return [fields.get("step") for _, fields in self.records]

    def outcomes(self) -> list[dict]:
        return [
            fields
            for _, fields in self.records
            if fields.get("step") in (Event.Completed, Event.Failed)
        ]


class StoreContract:
    """Behaviour every store shares."""

    def make(self):
        raise NotImplementedError

    def test_reading_an_unknown_key_gives_none(self):
        self.assertIsNone(self.make().read("a"))

    def test_a_written_snapshot_is_read_back(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=3, state="FAILED"))
        self.assertEqual(store.read("a").to_dict(), {"cycle": 3, "state": "FAILED"})

    def test_a_second_write_replaces_the_first(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=1))
        store.write("a", GenericMemento(cycle=2))
        self.assertEqual(store.read("a").cycle, 2)

    def test_keys_are_independent(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=1))
        store.write("b", GenericMemento(cycle=2))
        store.clear("a")
        self.assertIsNone(store.read("a"))
        self.assertEqual(store.read("b").cycle, 2)

    def test_clearing_an_unknown_key_is_not_an_error(self):
        self.make().clear("nothing")

    def test_a_key_that_is_not_a_plain_name_is_rejected(self):
        store = self.make()
        for key in ("", "../escape", "a/b", "a\\b", ".", "..", None, 3):
            with self.subTest(key=key), self.assertRaises(MementoStoreException):
                store.write(key, GenericMemento(cycle=1))

    def test_only_a_memento_can_be_written(self):
        with self.assertRaises(MementoStoreException):
            self.make().write("a", {"cycle": 1})

    # UC16 k.3-k.6, k.9: every call opens with Started and closes with one Completed.
    def assert_one_completed(self, recorder, action):
        self.assertTrue(all(level == "debug" for level, _ in recorder.records))
        self.assertEqual(recorder.records[0][1].get("step"), Event.Started)
        self.assertEqual(recorder.records[0][1].get("msg"), action)
        self.assertEqual(recorder.records[0][1].get("key"), "a")
        self.assertEqual(recorder.steps().count(Event.Completed), 1)
        self.assertEqual(len(recorder.outcomes()), 1)

    def test_a_successful_call_leaves_started_and_one_completed(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=1))
        cases = (
            (Event.Write, lambda: store.write("a", GenericMemento(cycle=2))),
            (Event.Read, lambda: store.read("a")),
            (Event.Clear, lambda: store.clear("a")),
            (Event.Read, lambda: store.read("a")),
        )
        for action, call in cases:
            with self.subTest(action=action):
                with Recorder(store) as recorder:
                    call()
                self.assert_one_completed(recorder, action)

    def test_reading_an_unknown_key_is_completed_with_found_false(self):
        store = self.make()
        with Recorder(store) as recorder:
            self.assertIsNone(store.read("a"))
        self.assert_one_completed(recorder, Event.Read)
        self.assertIs(recorder.outcomes()[0].get("found"), False)

    # UC16 k.1, k.6, k.7, k.9: an invalid key leaves Started and exactly one Failed.
    def test_an_invalid_key_leaves_started_and_one_failed(self):
        store = self.make()
        cases = (
            (Event.Write, lambda: store.write("a b", GenericMemento(cycle=1))),
            (Event.Read, lambda: store.read("a b")),
            (Event.Clear, lambda: store.clear("a b")),
        )
        for action, call in cases:
            with self.subTest(action=action):
                with Recorder(store) as recorder, self.assertRaises(MementoStoreException):
                    call()
                self.assertTrue(all(level == "debug" for level, _ in recorder.records))
                self.assertEqual(recorder.steps(), [Event.Started, Event.Failed])
                self.assertEqual(recorder.records[0][1].get("msg"), action)
                failed = recorder.outcomes()[0]
                self.assertEqual(failed.get("key"), "a b")
                self.assertEqual(failed.get("error"), "MementoStoreException")


class MemoryStoreTest(StoreContract, unittest.TestCase):
    def make(self):
        return MemoryMementoStore()

    def test_two_stores_do_not_share_snapshots(self):
        first, second = MemoryMementoStore(), MemoryMementoStore()
        first.write("a", GenericMemento(cycle=1))
        self.assertIsNone(second.read("a"))

    # UC14 (BR-09, §11 t. 6): a payload that cannot become a snapshot is a store error.
    def test_a_payload_that_cannot_become_a_snapshot_is_a_store_error(self):
        store = self.make()
        store._snapshots["a"] = {"level": "nonsense"}
        with self.assertRaises(MementoStoreException) as caught:
            store.read("a")
        self.assertIn("is corrupt: ValueError", str(caught.exception))
        self.assertIsNone(caught.exception.__context__)


class FileStoreTest(StoreContract, unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "snapshots"

    def make(self):
        return FileMementoStore(path=self.path)

    def test_the_same_path_resumes_in_a_new_store(self):
        self.make().write("a", GenericMemento(cycle=4, state="FAILED"))
        self.assertEqual(self.make().read("a").cycle, 4)

    def test_the_directory_is_created_on_the_first_write(self):
        self.assertFalse(self.path.exists())
        self.make().write("a", GenericMemento(cycle=1))
        self.assertTrue(self.path.is_dir())

    def test_an_enum_state_is_stored_as_its_name(self):
        self.make().write("a", GenericMemento(cycle=1, state=ProcessorState.FAILED))
        raw = json.loads((self.path / "a.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["state"], "FAILED")

    def test_no_temporary_file_is_left_behind(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=1))
        store.write("a", GenericMemento(cycle=2))
        self.assertEqual([p.name for p in self.path.iterdir()], ["a.json"])

    def test_a_corrupt_file_is_an_error_not_an_empty_read(self):
        self.path.mkdir()
        (self.path / "a.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(MementoStoreException):
            self.make().read("a")

    def test_a_file_that_is_not_an_object_is_an_error(self):
        self.path.mkdir()
        (self.path / "a.json").write_text("[1, 2]", encoding="utf-8")
        with self.assertRaises(MementoStoreException):
            self.make().read("a")

    def test_a_value_that_cannot_be_stored_leaves_the_previous_snapshot(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=1))
        with self.assertRaises(MementoStoreException):
            store.write("a", GenericMemento(cycle=2, handle=object()))
        self.assertEqual(store.read("a").cycle, 1)
        self.assertEqual([p.name for p in self.path.iterdir()], ["a.json"])

    # UC16 k.8, UC14 (BR-09, §11 t. 6): a payload that cannot become a snapshot is a corrupt
    # memento, reported as a store error, with no Completed and no attached foreign error.
    def test_a_failed_read_has_no_completed(self):
        self.path.mkdir()
        (self.path / "a.json").write_text(json.dumps({"level": "nonsense"}), encoding="utf-8")
        store = self.make()
        with Recorder(store) as recorder, self.assertRaises(MementoStoreException) as caught:
            store.read("a")
        self.assertEqual(recorder.steps(), [Event.Started, Event.Failed])
        self.assertIn("is corrupt: ValueError", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)

    # UC10 A4, k.6 (BR-10, §11 t. 8): a file that is not UTF-8 text is a corrupt memento.
    def test_a_file_that_is_not_utf8_is_corrupt(self):
        self.path.mkdir()
        (self.path / "a.json").write_bytes(b"\xff\xfe{}")
        with self.assertRaises(MementoStoreException) as caught:
            self.make().read("a")
        self.assertIn("is corrupt: UnicodeDecodeError", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)

    # UC16 k.7, k.9: an OSError while clearing leaves Started and one Failed.
    def test_a_failed_clear_leaves_one_failed(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=1))
        with (
            Recorder(store) as recorder,
            mock.patch.object(Path, "unlink", side_effect=OSError("CANARYVAL")),
            self.assertRaises(MementoStoreException),
        ):
            store.clear("a")
        self.assertEqual(recorder.steps(), [Event.Started, Event.Failed])
        self.assertEqual(recorder.outcomes()[0].get("error"), "MementoStoreException")

    # UC17 k.2-k.4, NFRQ-SCR-18 c.1-c.2: the foreign error leaves no trace in the store error.
    def assert_no_foreign_error(self, error, kind):
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)
        self.assertIn(f": {kind}", str(error))
        self.assertNotIn("CANARYVAL", str(error))
        self.assertNotIn("CANARYVAL", "".join(traceback.format_exception(error)))

    def test_a_foreign_error_is_not_carried_by_the_store_error(self):
        store = self.make()
        store.write("a", GenericMemento(cycle=1))
        self.path.joinpath("bad.json").write_text("{CANARYVAL", encoding="utf-8")
        canary = type("CANARYVAL", (), {})
        cases = (
            (
                "OSError on replace",
                mock.patch.object(os, "replace", side_effect=OSError("CANARYVAL")),
                lambda: store.write("a", GenericMemento(cycle=2)),
            ),
            (
                "PermissionError on read",
                mock.patch.object(Path, "read_text", side_effect=PermissionError("CANARYVAL")),
                lambda: store.read("a"),
            ),
            (
                "OSError on unlink",
                mock.patch.object(Path, "unlink", side_effect=OSError("CANARYVAL")),
                lambda: store.clear("a"),
            ),
            ("TypeError", nullcontext(), lambda: store.write("a", GenericMemento(cycle=canary()))),
            ("JSONDecodeError", nullcontext(), lambda: store.read("bad")),
        )
        for name, patch, call in cases:
            kind = name.split()[0]
            with self.subTest(path=name):
                with patch, self.assertRaises(MementoStoreException) as caught:
                    call()
                self.assert_no_foreign_error(caught.exception, kind)

    def test_a_missing_path_is_a_configuration_error(self):
        with self.assertRaises(MementoStoreException):
            FileMementoStore()
        with self.assertRaises(MementoStoreException):
            FileMementoStore(path="")


class ExecuteTest(unittest.TestCase):
    def test_algorithm_dispatches_to_write_read_and_clear(self):
        store = MemoryMementoStore()
        store.algorithm(None, action="write", key="a", memento=GenericMemento(cycle=1))
        self.assertEqual(store.algorithm(None, action="read", key="a").cycle, 1)
        store.algorithm(None, action="clear", key="a")
        self.assertIsNone(store.algorithm(None, action="read", key="a"))

    def test_an_unknown_action_is_rejected(self):
        with self.assertRaises(MementoStoreException):
            MemoryMementoStore().algorithm(None, action="truncate", key="a")


if __name__ == "__main__":
    unittest.main()
