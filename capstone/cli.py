"""Run the same plan, build and review cycle used by the web interface."""

import argparse
import sys
import unicodedata

from capstone.providers import (
    DEFAULT_LOCAL_RESPONSE_TOKENS, LOCAL_RESPONSE_TOKEN_OPTIONS, create_provider, default_model, default_provider,
)
from capstone.publish import BRANCH, configured_target, publish
from capstone.settings import output_dir
from capstone.workflow import DEFAULT_MAX_CALLS, MIN_CALLS, MAX_CALLS, approve, reject, run_workflow


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", nargs="?", help="Describe the app or source project to build")
    parser.add_argument("--provider", choices=("azure", "openai", "local"))
    parser.add_argument("--model", help="Azure deployment name, OpenAI model ID or local server model ID")
    parser.add_argument("--local-response-tokens", type=int, choices=LOCAL_RESPONSE_TOKEN_OPTIONS,
                        default=DEFAULT_LOCAL_RESPONSE_TOKENS,
                        help="Maximum tokens per local agent response (default 3000; local provider only)")
    parser.add_argument("--name", default="", help="Project name for the saved folder (default: a short name from the brief)")
    parser.add_argument("--output-format", choices=("html", "source"), default="html",
                        help="HTML app or source ZIP for running separately (default html)")
    parser.add_argument(
        "--max-calls", type=int, choices=range(MIN_CALLS, MAX_CALLS + 1, 2),
        default=DEFAULT_MAX_CALLS, help=f"Maximum calls for the initial build (default {DEFAULT_MAX_CALLS})",
    )
    args = parser.parse_args(argv)
    try:
        provider = args.provider or default_provider()
        model = default_model(provider) if args.model is None else args.model
        request = args.request if args.request is not None else input("App request: ")
        options = ({"local_response_tokens": args.local_response_tokens}
                   if args.local_response_tokens != DEFAULT_LOCAL_RESPONSE_TOKENS else {})
        with create_provider(provider, model, **options) as complete:
            print(f"Provider: {provider} | Deployment/model: {model} | Up to {args.max_calls} model calls.")
            if provider == "local":
                print(f"Response limit: {args.local_response_tokens:,} tokens per agent call.")
            run = run_workflow(request, complete, on_message=_show_message, max_calls=args.max_calls,
                               output_kind=args.output_format, name=args.name)
        if run.status != "awaiting_approval":
            print(run.error or "The review did not pass.", file=sys.stderr)
            return 1
        if run.output_kind == "source":
            print("Run this project separately. Review README.md and the source before running it.")
        decision = input("Type APPROVED to save the reviewed files, or press Enter to reject: ").strip()
        if decision not in {"APPROVED", "APPROVE"}:
            reject(run)
            print("Rejected.")
            return 0
        print(f"Saved {approve(run, output_dir())}")
        if run.output_kind == "source":
            return 0
        target = configured_target()
        if target and input(f"Type PUBLISH to send this HTML to {target} on {BRANCH}: ").strip() == "PUBLISH":
            print(publish(run, target))
        return 0
    except (EOFError, KeyboardInterrupt):
        print("\nStopped.", file=sys.stderr)
        return 130
    except (ValueError, OSError) as error:
        print(str(error) if isinstance(error, ValueError) else "Could not access local output.", file=sys.stderr)
        return 1


def _show_message(message) -> None:
    # Render untrusted text without allowing terminal escapes or bidi overrides.
    visible = "".join(
        char if char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cf"} else "�"
        for char in message.content
    )
    print(f"\n[{message.role}]\n{visible}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
