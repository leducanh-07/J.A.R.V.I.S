import asyncio
import logging
import logging.handlers
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import main
from jarvis.gateways import cli_gw

class LoggingAndCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old = os.getcwd()
        os.chdir(self.temp.name)

    def tearDown(self):
        for h in logging.getLogger().handlers:
            h.close()
        logging.getLogger().handlers.clear()
        os.chdir(self.old)
        self.temp.cleanup()

    def test_logging_configuration(self):
        main.configure_logging(False)
        root = logging.getLogger()
        handler = next(h for h in root.handlers if isinstance(h, logging.handlers.RotatingFileHandler))
        self.assertTrue(handler.baseFilename.lower().replace('/', '\\\\').endswith('\\logs\\jarvis.log'))
        self.assertEqual(handler.maxBytes, 5 * 1024 * 1024)
        self.assertEqual(handler.backupCount, 3)
        self.assertEqual(handler.encoding, 'utf-8')
        for name in ('httpx','httpcore','urllib3','playwright','asyncio','comtypes'):
            self.assertEqual(logging.getLogger(name).level, logging.WARNING)

    def test_redaction_and_debug_stream(self):
        record = logging.LogRecord('x', 20, '', 1, 'bot123456:ABC-xyz key=secret123', (), None)
        main.SecretRedactionFilter().filter(record)
        self.assertEqual(record.msg, 'bot[REDACTED] key=[REDACTED]')
        main.configure_logging(False)
        self.assertFalse(any(isinstance(h, logging.StreamHandler) and h.stream is sys.stdout for h in logging.getLogger().handlers))
        main.configure_logging(True)
        self.assertTrue(any(type(h) is logging.StreamHandler and h.stream is sys.stdout for h in logging.getLogger().handlers))

    def test_clean_terminal_text(self):
        got = cli_gw._clean_terminal_text('Working\n[Tool: run] {"x": 1} 2026-12-22 12:34:56\nTraceback (most recent call last):\nsecret')
        self.assertEqual(got, 'Working')
        self.assertEqual(cli_gw._clean_terminal_text('first\nsecond', single_line=True), 'first')
        streamed = "".join(cli_gw._clean_stream_token(t) for t in ["Hello", " sir,", " all", " systems", " ready."])
        self.assertEqual(streamed, "Hello sir, all systems ready.")

    def test_hud_references_absent(self):
        for name in ('main.py', 'jarvis/gateways/cli_gw.py'):
            self.assertNotIn('update_hud', (ROOT / name).read_text(encoding='utf-8'))

    def test_dryrun_no_execute_and_exact(self):
        kernel = type('K', (), {'execute': AsyncMock()})()
        with patch('jarvis.core.kernel._try_fast_path_dispatch', return_value={'tool':'x'}):
            result = asyncio.run(cli_gw.handle_cli_command(kernel, '/dryrun open browser'))
        self.assertIn('Fast-Path', result['text'])
        self.assertNotIn('{', result['text'])
        kernel.execute.assert_not_awaited()
        self.assertEqual(asyncio.run(cli_gw.handle_cli_command(kernel, '/dryrunner x'))['action'], 'kernel')

    def test_memory_commands_mocked(self):
        store = type('Store', (), {'get_top_memories': lambda self, limit: [{'key':'name','content':'Sir'}], 'delete_memory': lambda self, key: key == 'name'})()
        kernel = type('K', (), {'memory_manager': store})()
        listed = asyncio.run(cli_gw.handle_cli_command(kernel, '/memories'))
        deleted = asyncio.run(cli_gw.handle_cli_command(kernel, '/forget name'))
        self.assertIn('name: Sir', listed['text'])
        self.assertIn('deleted', deleted['text'])

if __name__ == '__main__':
    unittest.main(verbosity=2)


