from uuid import uuid4

from ave_hub.job_store import action_digest


def test_digest_binds_each_step_and_target():
    job, target, approver = uuid4(), uuid4(), uuid4()
    details = {"tool": "tasks.complete", "args": {"list": "work", "task": "done"}}
    fields = {"resolved_resources": {"work": "work", "done": "done"}, "registry_digest": "a" * 64}
    first = action_digest(job, 0, target, approver, details, fields)
    assert first != action_digest(job, 1, target, approver, details, fields)
    assert first != action_digest(job, 0, uuid4(), approver, details, fields)
