"""Edge-device command-line entry point."""

import argparse
import json
import sys

import requests

from sender import EdgeSender


def build_parser() -> argparse.ArgumentParser:
    """Create command-line arguments.

    Args:
        None.

    Returns:
        Configured ArgumentParser.
    """
    parser = argparse.ArgumentParser(description="Send Site SOS test events")
    parser.add_argument(
        "event",
        choices=[
            "health",
            "environment",
            "human",
            "fall",
            "detect-human",
            "detect-environment",
            "detect-both",
        ],
        help="Operation to execute",
    )
    parser.add_argument("--details", default=None, help="Optional event details")
    return parser


def main() -> int:
    """Execute an edge sender operation.

    Args:
        None.

    Returns:
        Process exit code.
    """
    parser = build_parser()
    args, detector_args = parser.parse_known_args()

    try:
        sender = EdgeSender()
        if args.event == "detect-human":
            from human_pose import main as run_human_detector

            run_human_detector(argv=detector_args, sender=sender)
            return 0
        if args.event == "detect-environment":
            if detector_args:
                parser.error("detect-environment does not accept extra arguments")
            from enviroment_pose import main as run_environment_detector

            run_environment_detector(sender=sender)
            return 0
        if args.event == "detect-both":
            from dual_detector import main as run_combined_detector

            run_combined_detector(argv=detector_args, sender=sender)
            return 0
        if args.event == "health":
            result = sender.check_health()
        elif args.event == "environment":
            result = sender.send_environment(args.details)
        elif args.event == "human":
            result = sender.send_human(args.details)
        else:
            result = sender.send_fall(args.details)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0
    except (requests.RequestException, RuntimeError, ValueError) as error:
        print(f"Edge operation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())