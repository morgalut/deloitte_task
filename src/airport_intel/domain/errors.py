"""Expected failures that become an explanation for the user, not a server error."""


class AnalysisError(ValueError):
    """Base class; str(e) is safe to show to the user."""


class UnknownAirport(AnalysisError):
    pass


class PeriodNotCovered(AnalysisError):
    pass


class InvalidQuery(AnalysisError):
    """The request combines choices that do not fit together; rephrasing it can fix that."""
