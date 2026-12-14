#!/usr/bin/python3
"""Register the smoke launcher for the current user's Google Chrome profiles."""

import base64
import hashlib
import json
from pathlib import Path
import shutil
import os
import shlex


root = Path(__file__).resolve().parent
manifest = json.loads((root / 'extension/manifest.json').read_text())
public_key = base64.b64decode(manifest['key'], validate=True)
extension_id = hashlib.sha256(public_key).hexdigest()[:32].translate(str.maketrans('0123456789abcdef', 'abcdefghijklmnop'))
name = 'com.aixuexi.gslearnwhat_smoke'
output = Path.home() / 'Library/Application Support/Google/Chrome/NativeMessagingHosts' / (name + '.json')
output.parent.mkdir(parents=True, exist_ok=True)
installation = Path.home() / 'Library/Application Support/GSLearnwhat Smoke'
installation.mkdir(mode=0o700, parents=True, exist_ok=True)
shutil.copyfile(root / 'native_host.py', installation / 'native_host.py')
terminal_script = installation / 'terminal_entry.py'
shutil.copyfile(root / 'terminal_entry.py', terminal_script)
terminal_command = installation / '运行本机冒烟.command'
terminal_command.write_text(f'#!/bin/zsh\nexec /usr/bin/python3 -I {shlex.quote(str(terminal_script))}\n', encoding='utf-8')
os.chmod(terminal_command, 0o700)
(installation / 'launcher.json').write_text(json.dumps({'launcher': str(root.parent / '运行学什么冒烟.command')}, ensure_ascii=False), encoding='utf-8')
runner = installation / 'native-host'
script = installation / 'native_host.py'
log = installation / 'native-host.stderr.log'
runner.write_text(f'#!/bin/sh\numask 077\nexec /usr/bin/python3 -I {shlex.quote(str(script))} 2>{shlex.quote(str(log))}\n', encoding='utf-8')
os.chmod(runner, 0o700)
settings = {
    'name': name,
    'description': '学什么 iOS 本机冒烟启动器',
    'path': str(runner),
    'type': 'stdio',
    'allowed_origins': [f'chrome-extension://{extension_id}/'],
}
output.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + '\n')
print('已注册 Chrome 本机启动器。')
print('扩展目录', root / 'extension')
