"""A collection attempt postponed until provider access is available."""


class ExternalCallDeferred(RuntimeError):
    def __init__(self, message, retry_at="", reason="rate-limited", *, requires_attention=None):
        super().__init__(message)
        self.retry_at = retry_at
        self.reason = reason
        self.requires_attention = (
            reason in {"access-denied", "configuration-required"}
            if requires_attention is None else requires_attention
        )
