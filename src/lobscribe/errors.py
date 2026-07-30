"""Exception hierarchy for lobscribe.

Every error surfaced to the user is a LobscribeError; cli.py catches it and
prints the message without a traceback. Anything else escaping as a traceback
is a bug in lobscribe, not user error.
"""


class LobscribeError(Exception):
    """Base class for all expected, user-facing failures."""


class ConfigError(LobscribeError):
    """The config file is missing, malformed, or internally inconsistent."""


class SpecError(ConfigError):
    """The [spec] section does not describe a usable document format."""


class ClaudeError(LobscribeError):
    """A `claude -p` invocation failed, or returned something unusable."""


class BudgetExceeded(ClaudeError):
    """A role hit its per-call cost cap before finishing.

    Carries the spend so the run total stays accurate: a capped call still costs
    money, and a role with Edit access may have already changed files before it
    was cut off.
    """

    def __init__(self, message: str, cost_usd: float = 0.0) -> None:
        super().__init__(message)
        self.cost_usd = cost_usd


class PublishError(LobscribeError):
    """A publish target could not produce its artifact."""


class ScopeViolation(LobscribeError):
    """A role modified a file it was not permitted to write."""
