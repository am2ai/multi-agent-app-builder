"""One submitted operation in a browser session, independent of page reruns."""

from dataclasses import replace
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from capstone.naming import project_name
from capstone.provider_http import cancel_provider_on
from capstone.providers import DEFAULT_LOCAL_RESPONSE_TOKENS, validate_local_response_tokens
from capstone.workflow import DEFAULT_MAX_CALLS, DEFAULT_REVISION_CALLS, WorkflowStopped, revise_workflow, run_workflow


_WORKER_SLOTS = BoundedSemaphore(2)
_SESSION_TIMEOUT = 60.0


class WebWork:
    def __init__(self):
        self.id = uuid4().hex
        self._thread = None
        self._lock = Lock()
        self._role = None
        self._messages = []
        self._stop = Event()
        self._lease_until = None
        self.stopped = False
        self.result = None
        self.error = None
        self.calls = 0
        self.duration = 0.0
        self.local_response_tokens = DEFAULT_LOCAL_RESPONSE_TOKENS

    @property
    def started(self):
        with self._lock:
            return self._thread is not None

    @property
    def finished(self):
        with self._lock:
            return self._thread is not None and not self._thread.is_alive()

    @property
    def stop_requested(self):
        return self._stop.is_set()

    def heartbeat(self):
        """Opt in to the browser lease and renew it on each live UI poll."""
        with self._lock:
            if self._thread is None or not self._should_stop_locked():
                self._lease_until = monotonic() + _SESSION_TIMEOUT

    def _should_stop_locked(self):
        if self._lease_until is not None and monotonic() >= self._lease_until:
            self._stop.set()
        return self._stop.is_set()

    def _should_stop(self):
        with self._lock:
            return self._should_stop_locked()

    def request_stop(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                return False
            self._stop.set()
            return True

    def start(self, provider_factory, provider, model, request, previous=None, prior_elapsed=0,
              *, max_calls=None, output_kind="html", name="", local_response_tokens=DEFAULT_LOCAL_RESPONSE_TOKENS):
        # Both clicks can arrive before the disabled button reaches the browser.
        with self._lock:
            if self._thread is not None:
                return
            if previous is not None and previous.status != "awaiting_approval":
                return
            validate_local_response_tokens(provider, local_response_tokens)
            self.provider = provider
            self.model = model
            self.request = request
            self.local_response_tokens = local_response_tokens
            self.is_revision = previous is not None
            self.name = previous.name if self.is_revision else project_name(name, request)
            self.output_kind = previous.output_kind if self.is_revision else output_kind
            self.max_calls = max_calls
            if self.max_calls is None:
                self.max_calls = DEFAULT_REVISION_CALLS if self.is_revision else DEFAULT_MAX_CALLS
            # Publish a revised draft to the UI only once it passes review.
            draft = replace(previous, messages=list(previous.messages)) if previous is not None else None
            slots = _WORKER_SLOTS

            def run_worker():
                try:
                    self._generate(provider_factory, request, draft, prior_elapsed)
                finally:
                    slots.release()

            thread = Thread(target=run_worker, name="app-builder", daemon=True)
            if not slots.acquire(blocking=False):
                raise ValueError("The app is busy. Wait for another run to finish and try again.")
            try:
                thread.start()
            except BaseException:
                slots.release()
                raise
            self._thread = thread

    def decide(self, action, run, *args):
        # A stale save/discard click can race the revision before the UI locks.
        with self._lock:
            if self._thread is not None:
                raise ValueError("A revision is already in progress.")
            return action(run, *args)

    def progress(self):
        with self._lock:
            return self._role, tuple(self._messages)

    def _generate(self, provider_factory, request, draft, prior_elapsed):
        started = monotonic()

        def record(message):
            with self._lock:
                self._messages.append(message)

        try:
            options = ({"local_response_tokens": self.local_response_tokens}
                       if self.local_response_tokens != DEFAULT_LOCAL_RESPONSE_TOKENS else {})
            with (cancel_provider_on(self._should_stop),
                  provider_factory(self.provider, self.model, **options) as complete):
                def turn(role, instructions, messages):
                    with self._lock:
                        if self._should_stop_locked():
                            raise WorkflowStopped()
                        self._role = role
                        self.calls += 1
                    return complete(role, instructions, messages)

                if draft is None:
                    self.result = run_workflow(request, turn, on_message=record, max_calls=self.max_calls,
                                               output_kind=self.output_kind, name=self.name,
                                               should_stop=self._should_stop)
                    self.stopped = self.result.status == "stopped"
                else:
                    self.result = revise_workflow(draft, request, turn, on_message=record, max_calls=self.max_calls,
                                                  should_stop=self._should_stop)
        except WorkflowStopped:
            self.stopped = True
            self.result = draft
        except ValueError as error:
            self.error = str(error) or "The provider could not complete the request."
        except Exception:
            self.error = "The workflow was interrupted. Please try again."
        finally:
            self.duration = monotonic() - started
            self.elapsed = prior_elapsed + self.duration
