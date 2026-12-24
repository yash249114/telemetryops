"""Turns the planner's answer into subtasks. Anything doubtful runs as a single agent."""

from dataclasses import dataclass, field

MAX_SUBTASKS = 8


@dataclass
class Subtask:
    id: str
    goal: str
    files: list[str] = field(default_factory=list)  # empty means the whole repo
    depends_on: list[str] = field(default_factory=list)
    acceptance: str = ""
    retries: int = 0

    def owns(self, path: str) -> bool:
        return not self.files or any(path == f or (f.endswith("/") and path.startswith(f)) for f in self.files)


def route(plan: dict) -> tuple[list[Subtask], str]:
    """Returns the subtasks in dependency order, or none with the reason for running single."""
    if plan.get("mode") != "swarm":
        return [], plan.get("reason") or "one area"
    subtasks = [Subtask(s["id"], s["goal"], s["files"], s["depends_on"], s["acceptance"]) for s in plan.get("subtasks", [])]
    if not 2 <= len(subtasks) <= MAX_SUBTASKS:
        return [], f"{len(subtasks)} subtasks"
    ids = {s.id for s in subtasks}
    if len(ids) != len(subtasks):
        return [], "duplicate subtask ids"
    if any(not s.files for s in subtasks):
        return [], "a subtask names no files"
    if any(set(s.depends_on) - ids for s in subtasks):
        return [], "a subtask depends on an unknown one"
    for i, a in enumerate(subtasks):
        for b in subtasks[i + 1:]:
            if any(b.owns(f) for f in a.files) or any(a.owns(f) for f in b.files):
                return [], f"{a.id} and {b.id} touch the same files"
    ordered: list[Subtask] = []
    while len(ordered) < len(subtasks):
        done = {s.id for s in ordered}
        ready = [s for s in subtasks if s.id not in done and set(s.depends_on) <= done]
        if not ready:
            return [], "circular dependencies"
        ordered += ready
    if not any(set(a.depends_on).isdisjoint({b.id}) and set(b.depends_on).isdisjoint({a.id})
               for i, a in enumerate(ordered) for b in ordered[i + 1:]):
        return [], "nothing can run in parallel"
    return ordered, plan.get("reason", "")


def owner(subtasks: list[Subtask], problem: str) -> Subtask:
    """The subtask whose files the problem mentions first. Later subtasks build on earlier ones, so they are the fallback."""
    hits = [(problem.find(f), s) for s in subtasks for f in s.files if f in problem]
    return min(hits, key=lambda h: h[0])[1] if hits else subtasks[-1]
