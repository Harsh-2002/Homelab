#!/usr/bin/env python3
"""Read-only OpenCode integration check. Never print credentials or full configs.

OpenCode is the only coding agent on l3b. The Claude CLI login is kept because
OpenCode's native Claude Agent provider uses it; no other client is configured.
"""
import json
from pathlib import Path
import shutil
import sys


def main():
    home = Path.home()
    op_path = home / '.config/opencode/opencode.json'
    opencode = json.loads(op_path.read_text())
    servers = opencode['mcp']['servers']
    expected = {'context7', 'shadcn', 'rea', 'nivra', 'orva', 'olx', 'kite'}
    browser_mcps = {'playwright', 'chrome-devtools'}
    failures = []
    for name in sorted(set(servers) | expected):
        entry = servers.get(name)
        if entry is None:
            if name not in browser_mcps and name in expected:
                failures.append(f'OpenCode: missing {name}')
            continue
        enabled = not entry.get('disabled', False) and entry.get('enabled', True)
        if name in browser_mcps:
            if enabled:
                failures.append(f'OpenCode: browser MCP {name} must be removed or disabled')
            continue
        if name != 'openviking' and enabled != (name in expected):
            failures.append(f'OpenCode: unexpected enabled state for {name}')
        print(f'{name}: scoped presence/enabled-state checked')
    if not shutil.which('playwright-cli'):
        failures.append('Playwright CLI is not installed')
    if not (home / '.agents/skills/playwright-cli/SKILL.md').is_file():
        failures.append('Playwright CLI official skill missing')
    print('Playwright CLI: installed and official skill present; browser MCPs forbidden')
    if not shutil.which('browser-use'):
        failures.append('Browser Use launcher missing: browser-use')
    for skill in ('browser-use', 'open-source'):
        if not (home / '.config/opencode/skills' / skill / 'SKILL.md').is_file():
            failures.append('Browser Use scoped skill missing: ' + skill)
    print('Browser Use: Docker launcher and two official skills checked for OpenCode')
    if not shutil.which('mdx'):
        failures.append('Global mdx CLI missing')
    if not (home / '.config/opencode/skills/mdx-sharing/SKILL.md').is_file():
        failures.append('mdx-sharing skill missing')
    print('mdx: global CLI and OpenCode sharing skill checked')
    if op_path.stat().st_mode & 0o077:
        failures.append('Credential-bearing agent config is not private')
    memory_plugins = [item for item in opencode.get('plugins', [])
                      if 'openviking' in (item if isinstance(item, str) else item.get('package', ''))]
    if '--memory' in sys.argv and len(memory_plugins) != 1:
        failures.append('OpenCode: expected exactly one official OpenViking plugin')
    if memory_plugins:
        memory_path = home / '.openviking/ovcli.conf'
        memory_config = json.loads(memory_path.read_text())
        if memory_path.stat().st_mode & 0o077:
            failures.append('OpenViking client config is not private')
        if memory_config.get('url') != 'https://memory.l3b.cc.cd' or not memory_config.get('api_key'):
            failures.append('OpenViking client endpoint/account key is not configured')
        if 'openviking' in servers:
            failures.append('OpenCode: duplicate configured OpenViking MCP; use the plugin-owned server')
        skill_root = home / '.local/share/openviking-plugin/node_modules/@openviking/opencode-plugin/skills'
        for name in ['openviking-memory', 'openviking-skills', 'ov-experience-memory']:
            if not (skill_root / name / 'SKILL.md').is_file():
                failures.append('OpenCode: bundled memory skill missing: ' + name)
        if str(skill_root) not in opencode.get('skills', []):
            failures.append('OpenCode: bundled memory skills directory not configured')
        print('OpenViking: official plugin, private account config and three bundled skills checked')
    if not (home / '.agents/skills/herdr-control/SKILL.md').is_file():
        failures.append('OpenCode: shared Herdr control skill missing')
    if not (home / '.agents/skills/microsandbox/SKILL.md').is_file():
        failures.append('Shared microsandbox skill missing')
    if not Path('/usr/local/bin/msb').exists():
        failures.append('microsandbox CLI missing from /usr/local/bin')
    print('microsandbox: global CLI and shared skill checked')
    if not (home / '.claude.json').is_file():
        failures.append('Claude CLI login missing; the OpenCode Claude Agent provider needs it')
    for failure in failures:
        print('FAIL: ' + failure, file=sys.stderr)
    if failures:
        return 1
    print('PASS: l3b OpenCode-only scope.')
    print('This checks configuration, not live connectivity, auth or model execution.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError):
        print('FAIL: unable to validate the OpenCode configuration; inspect locally without printing secrets', file=sys.stderr)
        sys.exit(1)
