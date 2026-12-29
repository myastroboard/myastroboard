"""Log-safe description of a failed outbound request."""

_MAX_CHAIN = 5


def _api_reason(error: BaseException) -> str | None:
    """The reason an API gave in its JSON error body, unless it holds a number (it could quote a parameter)."""
    body = error.args[0] if error.args else None
    reason = body.get('reason') if isinstance(body, dict) else None
    if not isinstance(reason, str) or not reason.strip() or any(char.isdigit() for char in reason):
        return None
    return reason.strip()[:120]


def describe_request_error(error: BaseException) -> str:
    """The exception types, HTTP status and API reason of a failed request, for a log line.

    The text of the exception is left out on purpose: it quotes the request URL, and the weather
    services take the position of the observing site as URL parameters.
    """
    names: list[str] = []
    status: object = None
    reason: str | None = None
    current: BaseException | None = error
    for _ in range(_MAX_CHAIN):
        if current is None:
            break
        name = type(current).__name__
        if name not in names:
            names.append(name)
        if status is None:
            status = getattr(getattr(current, 'response', None), 'status_code', None)
        reason = reason or _api_reason(current)
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    description = ' <- '.join(names)
    if isinstance(status, int):
        description += f', HTTP {status}'
    if reason:
        description += f', {reason}'
    return description
