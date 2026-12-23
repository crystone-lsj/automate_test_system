#!/usr/bin/python3
"""Receive Chrome Native Messaging requests and open the local smoke launcher."""

import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time


HOST_DIR = Path(__file__).resolve().parent
CONFIG_PATH = HOST_DIR / 'launcher.json'
LAUNCHER = (Path(json.loads(CONFIG_PATH.read_text(encoding='utf-8'))['launcher'])
            if CONFIG_PATH.is_file() else HOST_DIR.parent / '运行学什么冒烟.command')
IPA_NAME = re.compile(r'GSLearnwhat_[\w.-]+(?: \(\d+\))?\.ipa', re.IGNORECASE)


def app_path(value, expected_name, expected_size):
    path = Path(value)
    if not path.is_absolute() or not IPA_NAME.fullmatch(path.name):
        raise ValueError('下载文件名与「学什么」IPA 不匹配。')
    actual_name = re.sub(r' \(\d+\)(?=\.ipa$)', '', path.name, flags=re.IGNORECASE)
    if actual_name != expected_name:
        raise ValueError('下载文件名与这次构建的产物不匹配。')
    if type(expected_size) is not int or expected_size <= 0:
        raise ValueError('产物大小不有效。')
    return path


def launch(path, expected_size):
    pending = HOST_DIR / 'pending.json'
    with tempfile.NamedTemporaryFile(mode='w', dir=HOST_DIR, encoding='utf-8', delete=False) as file:
        staged = Path(file.name)
        json.dump({'ipa': str(path), 'size': expected_size}, file, ensure_ascii=False)
    try:
        os.link(staged, pending)
    except FileExistsError as error:
        raise ValueError('已有本机测试待启动。') from error
    finally:
        staged.unlink()

    try:
        subprocess.run(
            ['/usr/bin/open', '-b', 'com.apple.Terminal', str(HOST_DIR / '运行本机冒烟.command')],
            check=True, timeout=15, capture_output=True, text=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        pending.unlink(missing_ok=True)
        print((getattr(error, 'stderr', None) or str(error)).strip(), file=sys.stderr)
        raise ValueError('未能打开「终端」启动本机测试。') from error


def active_lock(path):
    """Return whether the runner lock belongs to a live local process."""
    if not path.is_dir():
        return False
    pid_file = path / 'pid'
    try:
        pid = int(pid_file.read_text(encoding='ascii').strip())
    except (OSError, ValueError):
        # Locks created by older launchers had no PID. A short grace period
        # preserves a just-created lock, while an old empty lock is stale.
        try:
            if time.time() - path.stat().st_mtime < 300:
                return True
            pid_file.unlink(missing_ok=True)
            path.rmdir()
            return False
        except OSError:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        try:
            pid_file.unlink(missing_ok=True)
            path.rmdir()
        except OSError:
            return True
        return False
    except PermissionError:
        return True
    return True


def lock_status():
    """Report the local runner lock and remove a lock owned by a dead PID."""
    return active_lock(LAUNCHER.parent / '.ios-smoke-tools/one-click.lock')


def respond(message):
    if not os.access(LAUNCHER, os.X_OK):
        raise ValueError('找不到可执行的本机冒烟启动脚本。')
    python_candidates = [
        LAUNCHER.parent / '.ios-smoke-tools/runner-venv/bin/python',
        LAUNCHER.parent / '.ios-smoke-tools/ft-tw-poc/bin/python',
    ]
    if not any(os.access(path, os.X_OK) for path in python_candidates):
        raise ValueError('请先运行「安装学什么测试环境.command」。')
    if message.get('action') == 'status':
        return {'ok': True, 'running': lock_status()}
    if message.get('action') == 'launch':
        if active_lock(LAUNCHER.parent / '.ios-smoke-tools/one-click.lock'):
            raise ValueError('已有测试在运行，结束后可再次点击。')
        expected_size = message.get('size')
        path = app_path(message.get('ipa', ''), message.get('name'), expected_size)
        launch(path, expected_size)
    elif message.get('action') != 'ping':
        raise ValueError('不支持此操作。')
    return {'ok': True}


def main():
    raw_size = sys.stdin.buffer.read(4)
    if len(raw_size) != 4:
        return
    size, = struct.unpack('=I', raw_size)
    if size > 65536:
        return
    try:
        result = respond(json.loads(sys.stdin.buffer.read(size)))
    except (ValueError, TypeError, AttributeError, OSError) as error:
        result = {'ok': False, 'message': str(error)}
    payload = json.dumps(result, ensure_ascii=False).encode()
    sys.stdout.buffer.write(struct.pack('=I', len(payload)) + payload)
    sys.stdout.buffer.flush()


if __name__ == '__main__':
    main()
