# SPDX-License-Identifier: GPL-3.0-or-later
"""用临时会话日志和 SQLite 数据库验证 Linux 桌面 Agent 的状态转换。"""

import json
import os
import select
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / 'gnome-extension/src'
sys.path.insert(0, str(SRC))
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
            response = kind.startswith(('function', 'custom_tool', 'web_search_call'))
            stream.write(json.dumps({'type': 'response_item' if response else 'event_msg',
                                     'timestamp': self.now,
                                     'payload': dict(type=kind, turn_id=turn, **fields)}) + '\n')

    def _states(self, after=0):
        return {s['session']: s['state'] for s in self.codex.sessions(self.now + after)}

    def _row(self):
        row, = self.codex.sessions(self.now)
        return row

    def _watch(self, setup, details=False):
        """用真实管道启动采集器，所有文件及索引均在本测试的临时目录内。"""
        providers = ['codex', '--codex-details'] if details else ['codex']
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import agent_activity as a; "
                + setup + f"; a.watch({providers!r})")
        child = subprocess.Popen([sys.executable, '-I', '-B', '-c', code, str(SRC)],
                                 env=dict(os.environ, CODEX_HOME=str(self.home)),
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)

        def stop():
            child.stdin.close()
            try:
                self.assertEqual(child.wait(timeout=2), 0)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
                child.stdout.close()

        self.addCleanup(stop)

        def read():
            self.assertTrue(select.select([child.stdout], [], [], 3)[0], '采集器未及时返回快照')
            return json.loads(child.stdout.readline())

        return read

    @unittest.skipUnless(sys.platform == 'linux', '需要 Linux inotify')
    def test_inotify_publishes_progress_without_action_change(self):
        path = self._file()
        self._event(path, 'task_started')
        self._event(path, 'item_completed', item=dict(type='CommandExecution'))
        read = self._watch('a.POLL_SECONDS = 30', details=True)
        self.assertEqual(read()[0]['phase'], 'command')
        for text in ('第一段进度', '第二段进度\n正文'):
            self._event(path, 'item_completed', item=dict(type='AgentMessage', phase='commentary',
                        content=[dict(type='Text', text=text)]))
            row, = read()
            self.assertEqual((row['phase'], row['commentary']), ('command', text))
        self._event(path, 'turn_aborted')
        self.assertNotIn('commentary', read()[0])

    @unittest.skipUnless(sys.platform == 'linux', '需要 Linux inotify')
    def test_inotify_log_lifecycle(self):
        # 将兜底间隔拉长，确保以下变化确实由 inotify 唤醒。
        read = self._watch('a.POLL_SECONDS = 30')
        self.assertEqual(read(), [])
        path = self._file()
        self._event(path, 'task_started')
        self.assertEqual(read()[0]['phase'], 'thinking')
        self._event(path, 'item_completed', item=dict(type='CommandExecution'))
        self.assertEqual(read()[0]['phase'], 'command')
        replacement = path.with_suffix('.tmp')
        replacement.write_bytes(path.read_bytes())
        self._event(replacement, 'task_complete')
        replacement.replace(path)
        self.assertEqual(read()[0]['state'], 'done')
        path.unlink()
        self.assertEqual(read(), [])

    @unittest.skipUnless(sys.platform == 'linux', '需要 Linux inotify')
    def test_inotify_rearms_day_and_watches_resumed_threads(self):
        old = self.home / 'sessions/2025/10/01/rollout-old.jsonl'
        old.parent.mkdir(parents=True)
        self._file('old').rename(old)
        self._event(old, 'task_started')
        db = sqlite3.connect(self.home / 'state_5.sqlite')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE threads(rollout_path, archived, updated_at)')
        db.execute('INSERT INTO threads VALUES (?, 0, ?)', (str(old), self.now))
        db.commit()
        self.day.rmdir()
        read = self._watch('a.POLL_SECONDS = 30')
        self.assertEqual(read()[0]['session'], 'old')
        self._event(old, 'item_completed', item=dict(type='CommandExecution'))
        self.assertEqual(read()[0]['phase'], 'command')
        self.day.mkdir()
        path = self._file()
        self._event(path, 'task_started')
        self.assertEqual(len(read()), 2)
        self.day.rename(self.day.with_name('moved'))
        self.assertEqual([row['session'] for row in read()], ['old'])
        self.day.mkdir()
        path = self._file('new')
        self._event(path, 'task_started')
        self.assertEqual({row['session'] for row in read()}, {'old', 'new'})

    @unittest.skipUnless(sys.platform == 'linux', '需要 Linux 管道')
    def test_poll_when_inotify_unavailable(self):
        read = self._watch('import ctypes; ctypes.CDLL = lambda name: object(); a.POLL_SECONDS = 0.1')
        self.assertEqual(read(), [])
        path = self._file()
        self._event(path, 'task_started')
        self.assertEqual(read()[0]['state'], 'working')
        self._event(path, 'task_complete')
        self.assertEqual(read()[0]['state'], 'done')

    def test_desktop_activity(self):
        path = self._file()
        self._event(path, 'task_started')
        self.assertEqual(self._row()['phase'], 'thinking')
        self._event(path, 'custom_tool_call', name='exec', call_id='outer', input='PRIVATE')
        command = dict(type='CommandExecution', command=['PRIVATE'], parsed_cmd=[{'type': 'unknown'}])
        self._event(path, 'item_started', item=command)
        self.assertFalse(self._row()['completed'])
        self._event(path, 'item_completed', item=dict(command, aggregated_output='PRIVATE'))
        self._event(path, 'custom_tool_call_output', call_id='outer', output='PRIVATE')
        self._event(path, 'item_completed', item=dict(type='Reasoning', raw_content=['PRIVATE']))
        row = self._row()
        self.assertEqual((row['phase'], row['completed']), ('command', True))
        self.assertNotIn('PRIVATE', str(row))
        self._event(path, 'custom_tool_call', name='apply_patch', call_id='patch')
        self._event(path, 'item_completed', item=dict(type='FileChange', id='patch', changes={'a': {}, 'b': {}}))
        self._event(path, 'custom_tool_call_output', call_id='patch', output='PRIVATE')
        row = self._row()
        self.assertEqual((row['phase'], row['count'], row['completed']), ('edit', 2, True))
        self._event(path, 'item_completed', item=dict(type='FileChange', status='failed'))
        self.assertEqual(self._row()['phase'], 'unchanged')
        self._event(path, 'task_complete')
        self.assertNotIn('phase', self._row())
        self._event(path, 'task_started', turn='b')
        self._event(path, 'item_completed', turn='a', item=command)
        self.assertEqual(self._row()['phase'], 'thinking')

    def test_parallel_calls_and_large_output(self):
        path = self._file()
        self._event(path, 'task_started')
        self._event(path, 'function_call', name='exec_command', call_id='cmd')
        self._event(path, 'function_call', name='request_user_input_async', call_id='q')
        self._event(path, 'custom_tool_call', name='apply_patch', call_id='patch')
        self.assertEqual(self._row()['state'], 'question')
        self._event(path, 'function_call_output', call_id='q')
        self.assertEqual(self._row()['phase'], 'edit')
        self._event(path, 'custom_tool_call_output', call_id='patch')
        self.assertEqual(self._row()['phase'], 'command')
        self._event(path, 'function_call_output', call_id='cmd', output='x' * MAX_LINE)
        self.assertTrue(self._row()['completed'])

    def test_opt_in_title_follows_thread_rename(self):
        path = self._file()
        self._event(path, 'task_started')
        self._event(path, 'item_completed', item=dict(type='AgentMessage', phase='commentary',
                                                     content=[dict(text='Checking\nfiles')]))
        db = sqlite3.connect(self.home / 'state_5.sqlite')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE threads(rollout_path, archived, updated_at, name, title)')
        prompt = '# Files mentioned by the user:\nPRIVATE\n## My request:\nfix\u202e   this'
        db.execute('INSERT INTO threads VALUES (?, 0, ?, NULL, ?)', (str(path), self.now, prompt))
        db.commit()
        self.assertNotIn('title', self._row())
        self.assertNotIn('detail', self._row())
        self.codex = Codex(self.home, details=True)
        self.assertEqual(self._row()['title'], 'fix this')
        self.assertEqual(self._row()['commentary'], 'Checking\nfiles')
        db.execute("UPDATE threads SET name='New title'")
        db.commit()
        self.assertEqual(self._row()['title'], 'New title')
        self._event(path, 'item_completed', item=dict(type='CommandExecution', parsed_cmd=[
            dict(type='read', name='README.md', command='PRIVATE')]))
        self.assertEqual(self._row()['detail'], 'README.md')
        self.assertEqual(self._row()['commentary'], 'Checking\nfiles')
        self.assertNotIn('PRIVATE', str(self._row()))

    def test_progress_is_independent_of_actions_and_turns(self):
        path = self._file()
        self._event(path, 'task_started')
        text = '我会先核对两份配置。\n\n' + '这里是完整的公开进度说明。' * 40
        self._event(path, 'item_completed', item=dict(type='AgentMessage', phase='commentary',
                    content=[dict(type='Text', text=text), dict(type='Other', text='PRIVATE')]))
        self._event(path, 'item_completed', item=dict(type='CommandExecution'))
        self.assertNotIn('commentary', self._row())
        self.codex = Codex(self.home, details=True)
        self.assertEqual(self._row()['commentary'], text)
        self.assertEqual(self._row()['phase'], 'command')
        self._event(path, 'agent_message', message='新\u202e进度\n第二行', phase='commentary')
        self._event(path, 'item_started', item=dict(type='AgentMessage', phase='commentary', text='PRIVATE'))
        self._event(path, 'item_completed', item=dict(type='AgentMessage', phase='final_answer', text='PRIVATE'))
        self._event(path, 'agent_message', message='PRIVATE', phase='final_answer')
        self._event(path, 'item_completed', item=dict(type='Reasoning', phase='commentary', text='PRIVATE'))
        self._event(path, 'function_call', name='request_user_input_async', call_id='q')
        self.assertEqual(self._row()['state'], 'question')
        self.assertEqual(self._row()['commentary'], '新进度\n第二行')
        self._event(path, 'task_complete')
        self.assertNotIn('commentary', self._row())
        self._event(path, 'task_started', turn='b')
        self._event(path, 'agent_message', phase='commentary', message='PRIVATE', turn='a')
        self.assertNotIn('commentary', self._row())

    def test_assistant_commentary_fallback_and_parallel_sessions(self):
        first, second = self._file(), self._file('two')
        self.codex = Codex(self.home, details=True)
        for path in first, second:
            self._event(path, 'task_started')

        def message(path, ms, text, role='assistant', phase='commentary', status='completed'):
            data = dict(type='message', role=role, phase=phase, status=status,
                        content=[dict(type='output_text', text=text)])
            with path.open('a') as stream:
                stream.write(json.dumps(dict(timestamp=f'2026-12-16T13:52:02.{ms}Z',
                                            type='response_item', payload=data)) + '\n')

        message(first, 123, 'First')
        message(second, 456, 'Second')
        message(first, 789, 'First')
        message(first, 800, 'PRIVATE', role='user')
        message(first, 810, 'PRIVATE', phase='final_answer')
        message(first, 820, 'PRIVATE', status='in_progress')
        self._event(first, 'item_completed', item=dict(type='FileChange'))
        rows = sorted(self.codex.sessions(self.now), key=lambda row: row['commentaryAt'])
        self.assertEqual([row['commentary'] for row in rows], ['First', 'Second'])
        self.assertEqual([row['commentaryAt'] % 1000 for row in rows], [123, 456])

    def test_tool_search_and_running_summary(self):
        path = self._file()
        self._event(path, 'task_started')
        self._event(path, 'web_search_call', status='completed', action={'query': 'topic'})
        self.assertNotIn('detail', self._row())
        self.codex = Codex(self.home, details=True)
        self.assertEqual(self._row()['detail'], 'topic')
        self._event(path, 'item_completed', item=dict(type='McpToolCall', tool='lookup',
                                                      arguments={'input': 'PRIVATE'}))
        self.assertEqual(self._row()['detail'], 'lookup')
        self._event(path, 'item_completed', item=dict(type='DynamicToolCall', namespace='codex_app',
                                                      tool='update_running_summary', success=True,
                                                      arguments={'summary': 'Reviewing changes'}))
        self.assertEqual(self._row()['detail'], 'Reviewing changes')
        self._event(path, 'function_call', name='request_user_input', call_id='q')
        self.assertNotIn('detail', self._row())
        self._event(path, 'task_complete', last_agent_message='PRIVATE')
        self.assertNotIn('detail', self._row())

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
