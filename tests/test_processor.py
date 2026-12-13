# Module name: tests/test_processor.py
# Tests for GenericProcessor (SyRS-PRC-processor): preconditions, the state machine across a pass, the flush
# schedule, failure handling and its state, the audit volume (2 + N INFO records), the write context
# and the destructor. Snapshots are in test_processor_restore.py and test_processor_checkpoint.py.
#
# Run from `workflow/`:
#   PYTHONPATH=src:../core/src python -m unittest tests.test_processor -v
import logging
import re
import unittest
from unittest.mock import MagicMock

from wattleflow.concrete.blackboard import GenericBlackboard
from wattleflow.concrete.exception import PipelineException, ProcessorException
from wattleflow.concrete.fault_tolerance import (
    CircuitBreakerInvoker,
    CircuitStateMachine,
)
from wattleflow.concrete.memento_store import MementoStoreException, MemoryMementoStore
from wattleflow.concrete.processor import GenericProcessor, ProcessorState
from wattleflow.core import IPipeline
from wattleflow.core.behavioural import ICommand
from wattleflow.enums.fault_tolerance import BreakerAction
from wattleflow.enums.operation import Operation

ITEMS = 4


class Processor(GenericProcessor):
    __slots__ = ()

    def create_generator(self):
        return iter(range(ITEMS))


class WithContext(Processor):
    __slots__ = ()

    @property
    def write_context(self):
        return {"skip": "x"}


class BrokenGenerator(Processor):
    __slots__ = ()

    def create_generator(self):
        raise RuntimeError("source down")


class SourceFailsAfterOne(Processor):
    __slots__ = ()
    failure = None

    def create_generator(self):
        yield 0
        raise type(self).failure


class GeneratorRefuses(Processor):
    __slots__ = ()
    failure = None

    def create_generator(self):
        raise type(self).failure


class UnreadableStore(MemoryMementoStore):
    __slots__ = ()

    def read(self, key):
        raise MementoStoreException(None, "corrupt")


def start_steps(logged):
    """The `Start` span records (Started, Completed, Failed) of one run, as their messages."""
    return [
        r.getMessage()
        for r in logged.records
        if r.levelno == logging.DEBUG and r.getMessage().startswith("Start [")
    ]


def failed_fields(steps):
    """Fields of every `Start` `Failed` record, as dicts."""
    return [dict(re.findall(r"'(\w+)=([^']*)'", m)) for m in steps if "'step=Failed'" in m]


def build(cls=Processor, fail_on=None, flush_result=True, **kwargs):
    seen = []

    def process(processor, facade):
        if facade == fail_on:
            raise RuntimeError("pipeline down")
        seen.append(facade)

    pipeline = MagicMock(spec=IPipeline)
    pipeline.process.side_effect = process
    blackboard = MagicMock(spec=GenericBlackboard)
    blackboard.flush.return_value = flush_result
    processor = cls(blackboard=blackboard, pipelines=[pipeline], level=logging.DEBUG, **kwargs)
    return processor, blackboard, pipeline, seen


class PreconditionTest(unittest.TestCase):
    def test_no_blackboard_is_refused_before_the_opening_record(self):
        processor = Processor(pipelines=[MagicMock(spec=IPipeline)], level=logging.DEBUG)
        with self.assertNoLogs(level=logging.INFO), self.assertRaises(ProcessorException):
            processor.start()

    def test_no_pipeline_is_refused_before_the_opening_record(self):
        processor = Processor(blackboard=MagicMock(spec=GenericBlackboard), level=logging.DEBUG)
        with self.assertNoLogs(level=logging.INFO), self.assertRaises(ProcessorException):
            processor.start()

    def test_a_refused_blackboard_opens_no_registration_span(self):
        processor, *_ = build()
        with self.assertNoLogs(level=logging.DEBUG), self.assertRaises(ProcessorException):
            processor.register_blackboard(object())

    def test_a_refused_pipeline_opens_no_registration_span(self):
        processor, *_ = build()
        with self.assertNoLogs(level=logging.DEBUG), self.assertRaises(ProcessorException):
            processor.register_pipeline(object())

    def test_an_accepted_registration_opens_and_closes_its_span(self):
        processor, *_ = build()
        pipeline = MagicMock(spec=IPipeline)
        with self.assertLogs(level=logging.DEBUG) as logged:
            processor.register_pipeline(pipeline)
        steps = [line for line in logged.output if "Register" in line]
        self.assertEqual(len(steps), 2)
        self.assertIn("Starting", steps[0])
        self.assertIn("Completed", steps[1])

    def test_create_generator_is_the_only_abstract_method(self):
        self.assertEqual(GenericProcessor.__abstractmethods__, frozenset({"create_generator"}))


class PassTest(unittest.TestCase):
    def test_every_item_goes_through_every_pipeline_in_order(self):
        processor, _, pipeline, seen = build()
        processor.start()
        self.assertEqual(seen, list(range(ITEMS)))
        self.assertEqual(processor.cycle, ITEMS)
        self.assertEqual(pipeline.process.call_count, ITEMS)

    def test_the_state_machine_ends_completed(self):
        processor, *_ = build()
        self.assertIs(processor._fsm.state, ProcessorState.IDLE)
        processor.start()
        self.assertIs(processor._fsm.state, ProcessorState.COMPLETED)

    def test_info_volume_is_two_plus_one_per_item(self):
        processor, *_ = build()
        with self.assertLogs(level=logging.INFO) as logged:
            processor.start()
        infos = [r for r in logged.records if r.levelno == logging.INFO]
        self.assertEqual(len(infos), 2 + ITEMS)

    def test_an_unsupported_operation_warns_and_returns_false(self):
        processor, *_ = build()
        with self.assertLogs(level=logging.WARNING):
            self.assertFalse(processor.operation(Operation.Stop))

    def test_operation_start_accepts_the_keywords_a_manager_forwards(self):
        processor, _, _, seen = build()
        self.assertTrue(processor.operation(Operation.Start, anything=1))
        self.assertEqual(len(seen), ITEMS)

    def test_operation_start_runs_the_pass(self):
        processor, *_ = build()
        self.assertTrue(processor.operation(Operation.Start))
        self.assertEqual(processor.cycle, ITEMS)


class FlushScheduleTest(unittest.TestCase):
    def test_the_canvas_is_flushed_after_every_item_by_default(self):
        processor, blackboard, *_ = build()
        processor.start()
        self.assertEqual(blackboard.flush.call_count, ITEMS)

    def test_without_flush_per_cycle_the_canvas_is_flushed_once_at_the_end(self):
        processor, blackboard, *_ = build(flush_per_cycle=False)
        processor.start()
        self.assertEqual(blackboard.flush.call_count, 1)

    def test_nothing_is_flushed_at_the_end_when_there_were_no_items(self):
        class Empty(Processor):
            __slots__ = ()

            def create_generator(self):
                return iter(())

        processor, blackboard, *_ = build(Empty, flush_per_cycle=False)
        processor.start()
        self.assertEqual(blackboard.flush.call_count, 0)

    def test_a_failed_pass_does_not_flush_at_the_end(self):
        processor, blackboard, *_ = build(fail_on=2, flush_per_cycle=False)
        with self.assertRaises(PipelineException):
            processor.start()
        self.assertEqual(blackboard.flush.call_count, 0)

    def test_the_write_context_reaches_every_flush(self):
        processor, blackboard, *_ = build(WithContext)
        processor.start()
        for call in blackboard.flush.call_args_list:
            self.assertEqual(call.kwargs["skip"], "x")
            self.assertIs(call.kwargs["caller"], processor)

    def test_the_write_context_is_empty_by_default(self):
        self.assertEqual(Processor().write_context, {})

    def test_the_flush_outcome_is_the_answer_of_the_last_item(self):
        for answer, expected in ((True, True), (False, False), ("yes", None), (None, None)):
            with self.subTest(answer=answer):
                processor, *_ = build(flush_result=answer)
                processor.start()
                self.assertIs(processor.flush_outcome, expected)

    def test_the_flush_outcome_is_unknown_without_a_flush(self):
        processor, *_ = build(flush_per_cycle=False)
        processor.start()
        self.assertIsNone(processor.flush_outcome)


class FailureTest(unittest.TestCase):
    def test_a_pipeline_failure_is_a_pipeline_exception_with_the_error_type(self):
        processor, *_ = build(fail_on=2)
        with self.assertRaises(PipelineException) as caught:
            processor.start()
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertIn("RuntimeError", str(caught.exception))
        self.assertEqual(processor.cycle, 2)

    def test_an_open_circuit_without_a_fallback_stops_the_pass_with_the_error_type(self):  # BR-FTL-24, BR-FTL-29
        machine = CircuitStateMachine(failure_threshold=1, reset_timeout=3600)
        machine.apply(BreakerAction.CALL)
        machine.apply(BreakerAction.FAILURE)
        command = MagicMock(spec=ICommand)
        invoker = CircuitBreakerInvoker(machine, command=command)
        processor, _, pipeline, seen = build()
        pipeline.process.side_effect = lambda processor, facade: invoker.invoke()
        with self.assertRaises(PipelineException) as caught:
            processor.start()
        self.assertIsNone(caught.exception.__cause__)
        self.assertIsNone(caught.exception.__context__)
        self.assertIn("CircuitOpenError", str(caught.exception))
        self.assertIs(processor._fsm.state, ProcessorState.FAILED)
        self.assertEqual(processor.cycle, 0)
        command.execute.assert_not_called()

    def test_it_is_not_wrapped_twice(self):
        processor, *_ = build(fail_on=1)
        with self.assertRaises(PipelineException) as caught:
            processor.start()
        self.assertNotIsInstance(caught.exception.__cause__, PipelineException)

    def test_a_pipeline_failure_leaves_the_machine_failed_so_that_a_resume_is_possible(self):
        processor, *_ = build(fail_on=1)
        with self.assertRaises(PipelineException):
            processor.start()
        self.assertIs(processor._fsm.state, ProcessorState.FAILED)

    def test_a_failure_before_the_pass_starts_is_a_processor_exception_and_changes_no_state(self):
        processor, *_ = build(BrokenGenerator)
        with self.assertRaises(ProcessorException):
            processor.start()
        self.assertIs(processor._fsm.state, ProcessorState.IDLE)  # START was never applied

    def test_a_failure_in_the_final_flush_fails_the_pass(self):
        processor, blackboard, *_ = build(flush_per_cycle=False)
        blackboard.flush.side_effect = RuntimeError("repository down")
        with self.assertRaises(ProcessorException):
            processor.start()
        self.assertIs(processor._fsm.state, ProcessorState.FAILED)


class FailureRecordTest(unittest.TestCase):
    """UC06 step 4, A1, A2, A7; k.14, k.17, k.18, k.20."""

    def path(self, name):
        """Build the processor for one path; return it and the exception `start()` must raise."""
        if name == "success":
            return build()[0], None
        if name == "pipeline":
            return build(fail_on=0)[0], PipelineException
        if name == "outside the document":
            processor, blackboard, *_ = build(flush_per_cycle=False)
            blackboard.flush.side_effect = RuntimeError("repository down")
            return processor, ProcessorException
        if name == "source in the pass":
            SourceFailsAfterOne.failure = RuntimeError("source down")
            return build(SourceFailsAfterOne)[0], ProcessorException
        if name == "pipeline exception from the source":
            SourceFailsAfterOne.failure = PipelineException(caller=None, error="source")
            return build(SourceFailsAfterOne)[0], PipelineException
        if name == "pipeline exception from the final flush":
            processor, blackboard, *_ = build(flush_per_cycle=False)
            blackboard.flush.side_effect = PipelineException(caller=None, error="flush")
            return processor, PipelineException
        if name == "processor exception in the pass":
            GeneratorRefuses.failure = ProcessorException(caller=None, error="refused")
            return build(GeneratorRefuses)[0], ProcessorException
        if name == "resume":
            return build(memento_store=UnreadableStore())[0], ProcessorException
        if name == "start from completed":
            processor = build()[0]
            processor.start()
            return processor, ProcessorException
        raise AssertionError(name)

    PATHS = (
        "success",
        "pipeline",
        "outside the document",
        "pipeline exception from the source",
        "pipeline exception from the final flush",
        "processor exception in the pass",
        "resume",
    )

    def run_path(self, name):
        processor, expected = self.path(name)
        error = None
        with self.assertLogs(level=logging.DEBUG) as logged:
            try:
                processor.start()
            except Exception as caught:
                error = caught
        if expected is None:
            self.assertIsNone(error)
        else:
            self.assertIsInstance(error, expected)
        return processor, error, start_steps(logged)

    def test_every_start_is_closed_once(self):  # k.14
        for name in self.PATHS:
            with self.subTest(path=name):
                _, error, steps = self.run_path(name)
                started = sum("'step=Started'" in m for m in steps)
                closed = sum("'step=Completed'" in m or "'step=Failed'" in m for m in steps)
                self.assertEqual(started, 1)
                self.assertEqual(closed, 1)

    def test_every_failure_record_has_cycles_and_a_kind(self):  # k.18
        for name in self.PATHS[1:]:
            with self.subTest(path=name):
                processor, error, steps = self.run_path(name)
                (fields,) = failed_fields(steps)
                self.assertEqual(fields.get("cycles"), str(processor.cycle))
                self.assertRegex(fields.get("error", ""), r"^[A-Za-z_]\w*$")

    def test_a_pipeline_failure_on_the_first_item_records_its_kind_and_no_cycles(self):  # k.18
        _, _, steps = self.run_path("pipeline")
        self.assertEqual(failed_fields(steps), [{"step": "Failed", "cycles": "0", "error": "RuntimeError"}])

    def test_a_pipeline_exception_outside_the_document_leaves_as_the_same_instance(self):  # k.17
        for name in ("pipeline exception from the source", "pipeline exception from the final flush"):
            with self.subTest(path=name):
                processor, expected = self.path(name)
                raised = (
                    SourceFailsAfterOne.failure
                    if "source" in name
                    else processor.blackboard.flush.side_effect
                )
                with self.assertLogs(level=logging.DEBUG) as logged:
                    with self.assertRaises(PipelineException) as caught:
                        processor.start()
                self.assertIs(caught.exception, raised)
                self.assertIs(processor._fsm.state, ProcessorState.FAILED)
                (fields,) = failed_fields(start_steps(logged))
                self.assertEqual(fields["error"], "PipelineException")
                self.assertEqual(fields["cycles"], str(processor.cycle))

    def test_a_wrapped_foreign_error_is_neither_cause_nor_context(self):  # k.20
        for name in (
            "pipeline",
            "source in the pass",
            "outside the document",
            "start from completed",
            "resume",
        ):
            with self.subTest(path=name):
                processor, expected = self.path(name)
                with self.assertRaises(expected) as caught:
                    processor.start()
                self.assertIsNone(caught.exception.__cause__)
                self.assertIsNone(caught.exception.__context__)


class ConstructorRecordTest(unittest.TestCase):
    def test_no_keyword_value_reaches_a_record(self):  # UC12 k.6; NFRQ-SCR-06 c.1
        with self.assertLogs(level=logging.DEBUG) as logged:
            build(secret_option="CANARYPW123")
        self.assertNotIn("CANARYPW123", "\n".join(logged.output))


class DestructorTest(unittest.TestCase):
    def test_discarding_a_processor_does_not_raise(self):
        processor, *_ = build()
        processor.start()
        processor.__del__()
        processor.__del__()  # a second call finds nothing and still does not raise

    def test_discarding_a_processor_clears_its_blackboard(self):  # FR-PRC-11 k.3
        processor, blackboard, *_ = build()
        processor.__del__()
        blackboard.clear.assert_called_once_with()

    def test_a_blackboard_that_cannot_clear_is_recorded_not_raised(self):  # FR-PRC-11 k.4
        processor, blackboard, *_ = build()
        blackboard.clear.side_effect = RuntimeError("canvas down")
        with self.assertLogs(type(processor).__name__, level="ERROR") as logs:
            processor.__del__()
        self.assertIn("canvas down", logs.output[0])

    def test_discarding_a_processor_that_never_finished_construction_does_not_raise(self):
        bare = Processor.__new__(Processor)
        bare.__del__()


if __name__ == "__main__":
    unittest.main()
