import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from noether.queue import Queue, TaskSpec
from noether.states import AttemptOutcome, AttemptPhase, ExperimentState, TaskSignal, TaskState


class TaskSpecTest(unittest.TestCase):
    def test_session_is_normalized_on_construction(self) -> None:
        """Ensure one session slot is recorded first and explicit valid requests are accepted."""
        resources = {"gpu": {"count": 2}}
        spec = TaskSpec("Train", "Run trials", resources=resources)
        self.assertEqual(list(spec.resources), ["sessions", "gpu"])
        self.assertEqual(spec.resources, {"sessions": {"count": 1}, **resources})
        self.assertEqual(resources, {"gpu": {"count": 2}})
        explicit = TaskSpec.parse(
            {"title": "Train", "prompt": "Run trials", "resources": spec.resources}
        )
        self.assertEqual(explicit, spec)
        self.assertEqual(spec.requirements(), spec.resources)

    def test_invalid_session_requirements_are_rejected(self) -> None:
        """Reject any session count other than exactly one integer at construction."""
        for count in (0, 2, True, 1.0):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "one session"):
                TaskSpec("Analyze", "Check results", resources={"sessions": {"count": count}})


class QueuePersistenceTest(unittest.TestCase):
    def test_load_legacy_records_and_persist_string_enum_values(self) -> None:
        """Read existing records without sessions and persist enum values using the old schema."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        project = Path(temporary.name)
        database = project / "queue.sqlite3"
        with closing(Queue(database)) as queue:
            experiment, task = queue.register(
                project, "legacy", "Question", 0, TaskSpec("Refine", "Refine question")
            )
            queue.db.execute(
                "UPDATE tasks SET spec = ?, state = ? WHERE id = ?",
                (json.dumps({"title": "Refine", "prompt": "Refine question"}), "queued", task.id),
            )
        with closing(Queue(database)) as reopened:
            current = reopened.task(task.id)
            self.assertIs(current.state, TaskState.QUEUED)
            self.assertEqual(current.spec.resources, {"sessions": {"count": 1}})
            claimed = reopened.begin(current)
            assert claimed is not None
            self.assertIs(claimed.state, TaskState.DISPATCHING)
            self.assertIs(reopened.attempts.get(claimed).phase, AttemptPhase.ALLOCATING)
            reopened.db.execute(
                "UPDATE attempts SET phase = ? WHERE task_id = ?", ("running", claimed.id)
            )
            reopened.signal(claimed.id, claimed.number, "complete")
            self.assertIs(reopened.task(claimed.id).signal, TaskSignal.COMPLETE)
            reopened.attempts.update(
                claimed,
                phase=AttemptPhase.RELEASING,
                outcome=AttemptOutcome.COMPLETED,
                next_state=TaskState.COMPLETED,
            )
            reopened.finish(claimed)
            self.assertIs(reopened.experiment_state(experiment.id), ExperimentState.COMPLETED)
            self.assertEqual(reopened.history(claimed.id)[0]["outcome"], "completed")
            result = reopened.db.execute(
                "SELECT state FROM tasks WHERE id = ?", (claimed.id,)
            ).fetchone()
            self.assertEqual(result["state"], "completed")
