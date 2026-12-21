"""What can go wrong with a request to a model service. Both protocols raise these, and llm.py decides by
them what to try again. The names are those of the openai package, whose place they have taken."""


class APIError(Exception):
    status_code: int | None = None

    def __init__(self, message: str, request=None, body=None):
        super().__init__(message)
        self.request, self.body = request, body


class APIConnectionError(APIError):
    def __init__(self, message: str = "Connection error.", request=None):
        super().__init__(message, request)


class APITimeoutError(APIConnectionError):
    def __init__(self, message: str = "Request timed out.", request=None):
        super().__init__(message, request)


class APIStatusError(APIError):
    """The service has answered, but not with 200."""

    def __init__(self, message: str, *, response, body=None):
        super().__init__(message, getattr(response, "request", None), body)
        self.response, self.status_code = response, response.status_code


class BadRequestError(APIStatusError):
    pass


class AuthenticationError(APIStatusError):
    pass


class PermissionDeniedError(APIStatusError):
    pass


class NotFoundError(APIStatusError):
    pass


class RateLimitError(APIStatusError):
    pass


class InternalServerError(APIStatusError):
    pass


_KINDS = {400: BadRequestError, 401: AuthenticationError, 403: PermissionDeniedError, 404: NotFoundError, 429: RateLimitError}


def of_response(response) -> APIStatusError:
    """For an answer that has been read. Its text matters: llm.py reads limits and refused parameters from it."""
    try:
        body = response.json()
    except ValueError:
        body = None
    found = body.get("error", body) if isinstance(body, dict) else None
    message = found.get("message") if isinstance(found, dict) else found
    if not isinstance(message, str) or not message:
        message = response.text.strip()[:1000]
    kind = _KINDS.get(response.status_code) or (InternalServerError if response.status_code >= 500 else APIStatusError)
    return kind(f"Error code: {response.status_code} - {message}", response=response, body=body)
