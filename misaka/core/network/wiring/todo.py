"""Per-card to-do tools; only a session that owns a card has a list to keep."""
from misaka.core.network import todo

SESSION_KINDS = {"card", "beast"}


def part(spec):
    if not spec.task_id:
        return None
    result = todo.TodoPart(spec.task_id, spec.sender or spec.role.rsplit("/", 1)[-1],
                           bounded_card=spec.card_file_scope is not None,
                           workflow_card=getattr(spec, "workflow_context", False))
    if getattr(spec, "workflow_context", False):
        result._track_workflow = True
    if spec.kind == "beast":
        result.tools = []
    return result
