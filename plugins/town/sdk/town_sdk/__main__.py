"""`town-run <command ...>`: run a command with AWS call recording on, in it and in the Python processes it starts."""
import os
import sys

from . import session


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: town-run <command> [arguments]")
    here = os.path.dirname(os.path.abspath(__file__))
    os.environ["PYTHONPATH"] = os.pathsep.join(p for p in (os.path.join(here, "auto"), os.path.dirname(here), os.environ.get("PYTHONPATH")) if p)
    session()
    os.execvp(sys.argv[1], sys.argv[1:])


if __name__ == "__main__":
    main()
