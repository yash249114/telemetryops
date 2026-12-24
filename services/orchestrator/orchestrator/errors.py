class TaskFailed(Exception):
    """Ends the task as failed. The message is the report the owner reads."""


class TaskCancelled(Exception):
    pass
