"""Independent requests sessions with one transport policy for both sources."""
from requests.adapters import HTTPAdapter
from requests.sessions import Session as RequestsSession
from urllib3.util.retry import Retry
import requests


class TimedGetAdapter(HTTPAdapter):
    def __init__(self, *, default_timeout, retries):
        self.default_timeout = default_timeout
        self.get_retry = Retry(
            total=retries, connect=retries, read=0, status=0, redirect=0,
            other=0, allowed_methods=frozenset({'GET', 'HEAD'}),
            backoff_factor=0.25, respect_retry_after_header=False,
        )
        super().__init__(max_retries=0)

    def send(self, request, **kwargs):
        if kwargs.get('timeout') is None:
            kwargs['timeout'] = self.default_timeout
        # A session is owned by a single worker. Application-level retries
        # own streaming/range failures and rate-limit backoff.
        self.max_retries = self.get_retry if request.method in {'GET', 'HEAD'} else Retry(total=0)
        return super().send(request, **kwargs)


def create_session(*, user_agent, timeout=(15, 30), headers=None, proxies=None,
                   adapter_retries=1):
    """Create an independent session, honoring system proxies and optional overrides.

    Set adapter_retries=0 when a caller already has an explicit retry budget.
    Never retry partially consumed bodies at the transport layer.
    """
    session = requests.Session()
    session.headers['User-Agent'] = user_agent
    if headers:
        session.headers.update(headers)
    # Real requests sessions own their adapters; injected protocol-compatible
    # sessions (for offline transports) keep their own retry/timeout behavior.
    if isinstance(session, RequestsSession):
        for scheme in ('https://', 'http://'):
            previous = session.get_adapter(scheme)
            session.mount(scheme, TimedGetAdapter(
                default_timeout=timeout, retries=max(0, min(int(adapter_retries), 2))))
            previous.close()
        if proxies:
            session.proxies.update(proxies)
    return session
