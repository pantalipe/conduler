"""Explicit, separate read-only Analytics connection. Never starts from a report."""
import argparse
import json
from auth import analytics_auth


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("status", "authorize"))
    parser.add_argument("channel", choices=("bitcoinfacil", "pandapoints"))
    args = parser.parse_args(argv)
    try:
        if args.command == "authorize":
            analytics_auth.authorize(args.channel)
            print("Separate read-only Analytics authorization saved for " + args.channel)
        else:
            print(json.dumps(analytics_auth.status(args.channel)))
        return 0
    except (ValueError, OSError):
        print("Analytics connection unavailable; check the selected channel and separate read-only configuration.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
