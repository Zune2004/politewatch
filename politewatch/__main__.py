"""Start of `politewatch` and `python -m politewatch`: a half-finished install gets a plain message."""

import sys


def main(argv=None):
    try:
        from .cli import main as run
    except ModuleNotFoundError as error:
        if not error.name or error.name.split(".")[0] == __package__:
            raise
        print(f"politewatch: the install is not complete ({error.name} is missing). Run: python -m pip install politewatch", file=sys.stderr)
        return 1
    return run(argv)


if __name__ == "__main__":
    raise SystemExit(main())
