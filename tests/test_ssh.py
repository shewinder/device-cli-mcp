import asyncio
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

import asyncssh
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from device_cli_mcp.config import Device


class SSHTest(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def device(self, interactive=False, trust=True, allow_pty=True, policy="strict", hosts_path=None):
        closed = asyncio.Event()

        class Login(asyncssh.SSHServer):
            def connection_lost(self, exc):
                closed.set()

            def password_auth_supported(self):
                return not interactive

            def validate_password(self, username, password):
                return (username, password) == ('operator', 'sample')

            def kbdint_auth_supported(self):
                return interactive

            def get_kbdint_challenge(self, username, lang, submethods):
                return ('Login', '', 'en', [('Password: ', False)])

            def validate_kbdint_response(self, username, responses):
                return username == 'operator' and responses == ['sample']

        async def shell(process):
            cols, rows, *_ = process.get_terminal_size()
            process.stdout.write(f'{process.get_terminal_type()} {cols}x{rows}\r\nbox> ')
            if await process.stdin.readexactly(5) == 'menu\r':
                process.stdout.write('menu\r\n')
                await asyncio.sleep(0.25)
                process.stderr.write('submenu --More--')
                if await process.stdin.read(1) == ' ':
                    process.stdout.write('\r\nsubmenu> ')
            await process.stdin.read()
            process.exit(0)

        key = asyncssh.generate_private_key('ssh-ed25519')
        async with asyncssh.listen('127.0.0.1', 0, server_factory=Login, server_host_keys=[key],
                                   process_factory=shell, line_editor=False, allow_pty=allow_pty) as listener:
            port = listener.get_port()
            with tempfile.TemporaryDirectory() as directory:
                hosts = hosts_path or Path(directory, 'known_hosts')
                trusted = key if trust else asyncssh.generate_private_key('ssh-ed25519')
                if trust is not None:
                    hosts.write_bytes(f'[127.0.0.1]:{port} '.encode() + trusted.export_public_key())
                params = StdioServerParameters(command=sys.executable, args=[
                    '-m', 'device_cli_mcp.server', '--ssh-known-hosts', str(hosts),
                    '--ssh-host-key-policy', policy,
                    '--session-idle-timeout', '1',
                ])
                async with stdio_client(params) as streams, ClientSession(*streams) as client:
                    await client.initialize()
                    yield client, dict(host='127.0.0.1', port=port, protocol='ssh',
                                       username='operator', password='sample'), closed

    def test_protocol_defaults(self):
        for protocol, port, enter in [('telnet', 23, 'CRLF'), ('ssh', 22, 'CR')]:
            device = Device.for_protocol('example', protocol, None, None)
            self.assertEqual((device.port, device.enter), (port, enter))
        override = Device.for_protocol('example', 'ssh', 23, 'LF')
        self.assertEqual((override.port, override.enter), (23, 'LF'))

    async def test_first_use_then_changed_key(self):
        with tempfile.TemporaryDirectory() as directory:
            hosts = Path(directory, 'ssh', 'known_hosts')
            async with self.device(trust=None, policy='accept-new', hosts_path=hosts) as (client, args, _):
                for _ in range(2):
                    result = await client.call_tool('open', args)
                    self.assertFalse(result.isError, result.content)
                    await client.call_tool('close', {'session_id': result.structuredContent['session_id']})
                label = f'[127.0.0.1]:{args["port"]} '.encode()
                self.assertTrue(hosts.read_bytes().startswith(label))
                self.assertEqual(len(hosts.read_bytes().splitlines()), 1)
                replacement = label + asyncssh.generate_private_key('ssh-ed25519').export_public_key()
                hosts.write_bytes(replacement)
                result = await client.call_tool('open', args)
                self.assertTrue(result.isError)
                self.assertIn('host key verification failed', result.content[0].text)
                self.assertEqual(hosts.read_bytes(), replacement)

    async def test_password_shell_and_close(self):
        async with self.device() as (client, args, closed):
            view = await client.call_tool('open', dict(args, cols=100, rows=30))
            self.assertFalse(view.isError, view.content)
            self.assertIn('vt100 100x30', view.structuredContent['screen'])
            sid = view.structuredContent['session_id']
            for actions, expected in [([{'text': 'menu'}, {'key': 'Enter'}], '--More--'),
                                      ([{'key': 'Space'}], 'submenu>')]:
                view = await client.call_tool('interact', dict(session_id=sid, actions=actions,
                    wait_ms=2000, since=view.structuredContent['revision']))
                self.assertFalse(view.isError, view.content)
                self.assertIn(expected, view.structuredContent['new_output'])
            self.assertFalse((await client.call_tool('close', {'session_id': sid})).isError)
            await asyncio.wait_for(closed.wait(), 2)

    async def test_keyboard_interactive_idle_cleanup(self):
        async with self.device(interactive=True) as (client, args, closed):
            result = await client.call_tool('open', args)
            self.assertFalse(result.isError, result.content)
            await asyncio.wait_for(closed.wait(), 4)
            stale = await client.call_tool('interact', dict(session_id=result.structuredContent['session_id'], actions=[]))
            self.assertTrue(stale.isError)

    async def test_open_errors(self):
        for options, password, expected in [({}, 'wrong', 'authentication failed'),
                ({'trust': False}, 'sample', 'host key verification failed'),
                ({'allow_pty': False}, 'sample', 'PTY/shell request failed')]:
            with self.subTest(expected=expected):
                async with self.device(**options) as (client, args, closed):
                    result = await client.call_tool('open', dict(args, password=password))
                    self.assertTrue(result.isError)
                    self.assertIn(expected, result.content[0].text)
                    await asyncio.wait_for(closed.wait(), 2)
