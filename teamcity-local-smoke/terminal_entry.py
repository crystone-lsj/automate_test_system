#!/usr/bin/python3
"""Read a single browser request in Terminal and run the configured launcher."""

import json
import os
from pathlib import Path
import sys


def main():
    directory = Path(__file__).resolve().parent
    pending = directory / 'pending.json'
    try:
        with pending.open(encoding='utf-8') as file:
            # An open descriptor keeps the request intact after it is unlinked.
            pending.unlink()
            job = json.load(file)
    except FileNotFoundError:
        sys.exit('没有待运行的本机冒烟任务。')

    launcher = json.loads((directory / 'launcher.json').read_text(encoding='utf-8'))['launcher']
    env = dict(os.environ, IOS_SMOKE_EXPECTED_BYTES=str(job['size']))
    os.execve('/bin/zsh', ['/bin/zsh', launcher, job['ipa']], env)


if __name__ == '__main__':
    main()
