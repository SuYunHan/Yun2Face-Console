"""Non-interactive child. stdout is a private pipe, never a user-facing log."""
import base64
import json
import sys
from contextlib import redirect_stdout

from tools.Login import Login


def main(path):
    with redirect_stdout(sys.stderr):
        result = Login.main(path, interactive=False)
    if not result:
        print("LOGIN_FAIL")
        return 1
    print("LOGIN_DATA", base64.b64encode(json.dumps(result).encode()).decode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
