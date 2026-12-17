"""Mount as /supply/controller/sync_supply.py for locked canary/release callbacks."""
from fable import main


if __name__ == '__main__':
    raise SystemExit(main(round_locked=True))
