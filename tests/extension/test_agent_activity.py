# SPDX-License-Identifier: GPL-3.0-or-later
"""用临时会话日志和 SQLite 数据库验证 Linux 桌面 Agent 的状态转换。"""

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'gnome-extension/src'))
from agent_activity import Antigravity, Codex, FINISHED, MAX_LINE, SILENCE


class AgentActivityTest(unittest.TestCase):
    """在隔离目录中模拟两个桌面应用，不访问用户对话。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.now = int(time.time())
        self.day = self.home / 'sessions' / time.strftime('%Y/%m/%d')
        self.day.mkdir(parents=True)
        self.codex = Codex(self.home)

    def _file(self, sid='one', source='vscode'):
        path = self.day / f'rollout-{sid}.jsonl'
        path.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': sid, 'cwd': '/home/somebody/isle', 'source': source, 'thread_source': 'user',
            'base_instructions': 'PRIVATE'
        }}) + '\n')
        return path

    def _event(self, path, kind, turn='a', **fields):
        with path.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item' if kind.startswith('function') else 'event_msg',
                                     'timestamp': self.now,
                                     'payload': dict(type=kind, turn_id=turn, **fields)}) + '\n')

    def _states(self, after=0):
        return {s['session']: s['state'] for s in self.codex.sessions(self.now + after)}

    def test_concurrent_turns(self):
        a = self._file()
        b = self._file('two', 'cli')
        for path in [a, b, self._file('review', {'subagent': {'other': 'guardian'}})]:
            self._event(path, 'task_started', started_at=self.now - 20)
        self.assertEqual(self._states(), {'one': 'working', 'two': 'working'})
        self._event(a, 'task_complete', last_agent_message='PRIVATE')
        self._event(b, 'turn_aborted')
        self.assertEqual(self._states(), {'one': 'done', 'two': 'stopped'})
        self._event(a, 'task_started', turn='b')
        self._event(a, 'task_complete', turn='a')
        self.assertEqual(self._states(FINISHED), {'one': 'working'})
        self.assertEqual(self._states(SILENCE + 1), {})
        self.assertNotIn('PRIVATE', str(list(Codex(self.home).sessions(self.now))))

    def test_question_and_partial_lines(self):
        path = self._file()
        self._event(path, 'task_started')
        self._event(path, 'function_call', name='request_user_input', call_id='q')
        self._event(path, 'function_call_output', call_id='other', output='x' * MAX_LINE)
        self.assertEqual(self._states(), {'one': 'question'})
        with path.open('a') as f:
            f.write('bad json\n{"type":"response_item","payload":{"type":"function_call_output",')
        self.assertEqual(self._states(), {'one': 'question'})
        with path.open('a') as f:
            f.write('"call_id":"q"}}\n')
        self.assertEqual(self._states(), {'one': 'working'})
        self._event(path, 'task_failed')
        self.assertEqual(self._states(), {'one': 'failed'})
        path.unlink()
        self.assertEqual(self._states(), {})

    def test_resumed_old_session(self):
        path = self._file()
        old = self.home / 'sessions/2025/10/01' / path.name
        old.parent.mkdir(parents=True)
        path.rename(old)
        self._event(old, 'task_started')
        self.assertEqual(self._states(), {})
        db = sqlite3.connect(self.home / 'state_5.sqlite')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE threads(rollout_path, archived, updated_at)')
        db.execute('INSERT INTO threads VALUES (?, 0, ?)', (str(old), self.now))
        db.commit()
        self.assertEqual(self._states(), {'one': 'working'})

    def test_antigravity_wal(self):
        path = self.home / 'conversation_summaries.db'
        agy = Antigravity(path)
        self.assertEqual(list(agy.sessions(self.now)), [])
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('CREATE TABLE conversation_summaries(conversation_id, status, not_fully_idle, killed, '
                   'last_user_input_time, last_modified_time, workspace_uris)')
        moment = datetime.fromtimestamp(self.now, timezone.utc).isoformat(' ')
        db.execute("INSERT INTO conversation_summaries VALUES ('a','CASCADE_RUN_STATUS_IDLE',0,0,?,?,?)",
                   (moment, moment, '["file:///home/user/space%20name"]'))
        db.commit()
        self.assertEqual(list(agy.sessions(self.now)), [])
        for status, busy, killed, expect in [('RUNNING', 1, 0, 'working'), ('IDLE', 1, 0, 'working'),
                                             ('IDLE', 0, 0, 'done'), ('BUSY', 0, 0, 'working'),
                                             ('CANCELING', 0, 1, 'stopped')]:
            db.execute('UPDATE conversation_summaries SET status=?,not_fully_idle=?,killed=?',
                       ('CASCADE_RUN_STATUS_' + status, busy, killed))
            db.commit()
            row, = agy.sessions(self.now)
            self.assertEqual((row['state'], row['project'], row['since']), (expect, 'space name', self.now))
        self.assertEqual(list(agy.sessions(self.now + FINISHED)), [])


if __name__ == '__main__':
    unittest.main()
