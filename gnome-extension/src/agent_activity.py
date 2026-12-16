# SPDX-License-Identifier: GPL-3.0-or-later
"""只读跟踪本机 Codex 和 Antigravity，会话变化时向 Isle 输出一行 JSON。"""

import json
import os
import select
import sqlite3
import stat
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

# 进程异常退出时可能没有结束事件。静默超时只移除状态，不推断成功。
SILENCE = 30 * 60
FINISHED = 15
# 启动时只回看近期记录的尾部，运行期间从上次完整行结束的位置继续。
TAIL = 8 * 1024 * 1024
MAX_LINE = 512 * 1024


def timestamp(value):
    """将本地记录中的秒数或 ISO 时间转为 Unix 秒，未知时间返回 0。"""
    try:
        if isinstance(value, str):
            instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=timezone.utc)
            value = instant.timestamp()
        return int(value)
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def project(path):
    """仅返回工作目录末级名称，清除换行符及双向文本控制字符。"""
    return ''.join(c for c in Path(path).name if c.isprintable())[:60]


def stamp(path):
    """返回文件标识、修改时间和长度，文件尚未创建时返回空。"""
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode):
            return info.st_ino, info.st_mtime_ns, info.st_size
        return None
    except OSError:
        return None


def query(path, sql, args=()):
    """以只读模式读取数据库的指定列，短暂占用时交给下次轮询重试。"""
    # 未打开的 WAL 数据库即使只读也可能创建 -shm 文件。没有日志时只读现有快照。
    uri = path.as_uri() + '?mode=ro'
    if not stamp(Path(str(path) + '-wal')) and not stamp(Path(str(path) + '-journal')):
        uri += '&immutable=1'
    with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
        return db.execute(sql, args).fetchall()


class Rollout:
    """跟踪单个 Codex 会话的本轮状态，不保存对话、命令或工具输出。"""

    def __init__(self, path):
        self.path = path
        self.offset = 0  # 最后一条完整记录的结束位置
        self.file = None
        self.session = None
        self.turn = None  # 排除迟到的上一轮结束事件
        self.question = None
        self.state = None
        self.since = self.ended = 0

    def _event(self, record):
        data = record.get('payload')
        if not isinstance(data, dict):
            return
        kind = data.get('type')
        if record.get('type') == 'event_msg':
            turn = data.get('turn_id')
            when = timestamp(record.get('timestamp'))
            if kind == 'task_started':
                self.turn, self.question = turn, None
                self.since = timestamp(data.get('started_at')) or when
                self.state = 'working'
            elif turn and self.turn and self.turn != turn:
                return
            elif kind in ('task_complete', 'turn_aborted', 'task_failed'):
                self.ended = when
                self.state = {'task_complete': 'done', 'turn_aborted': 'stopped', 'task_failed': 'failed'}[kind]
        elif record.get('type') == 'response_item' and self.state in ('working', 'question'):
            if kind == 'function_call' and data.get('name') in ('request_user_input', 'request_user_input_async'):
                # 异步提问不阻塞工具执行，仍需提示用户有问题待答。
                self.question = data.get('call_id')
                self.state = 'question'
            elif kind == 'function_call_output' and self.question and self.question == data.get('call_id'):
                self.question = None
                self.state = 'working'

    def read(self, info):
        """按文件标识和大小增量读取，截断或替换后从头识别会话。"""
        if info == self.file:
            return
        if self.file and (self.file[0] != info[0] or info[2] <= self.file[2]):
            self.__init__(self.path)
        with self.path.open('rb') as stream:
            if not self.offset:
                first = stream.readline(MAX_LINE)
                if not first.endswith(b'\n'):
                    return
                meta = json.loads(first)
                if not isinstance(meta, dict):
                    return
                data = meta.get('payload', {})
                if (meta.get('type') != 'session_meta' or not isinstance(data, dict)
                        or not isinstance(data.get('id'), str)
                        or data.get('source') not in ('vscode', 'cli', 'app-server')
                        or data.get('thread_source') not in (None, 'user')):
                    self.file = info
                    return
                self.session = data['id'][:100]
                self.project = project(str(data.get('cwd') or ''))
                self.offset = stream.tell()
            if not self.file and info[2] - self.offset > TAIL:
                stream.seek(info[2] - TAIL - 1)
                while True:
                    part = stream.readline(MAX_LINE)
                    if not part or part.endswith(b'\n'):
                        break
                self.offset = stream.tell()
            stream.seek(self.offset)
            while stream.tell() < info[2]:
                line = stream.readline(MAX_LINE)
                if not line:
                    break
                if not line.endswith(b'\n'):
                    if len(line) < MAX_LINE:
                        break
                    # 大图和工具结果可能占数 MB，不把整行载入内存。
                    while line and not line.endswith(b'\n'):
                        line = stream.readline(MAX_LINE)
                    self.offset = stream.tell()
                    continue
                self.offset = stream.tell()
                # 不解码普通请求、工具输出和消息正文。
                prefix = line[:256]
                lifecycle = any(key in prefix for key in (b'task_started', b'task_complete',
                                                          b'turn_aborted', b'task_failed'))
                question = b'function_call' in prefix and (self.question or b'request_user_input' in line)
                if not lifecycle and not question:
                    continue
                try:
                    record = json.loads(line)
                    if isinstance(record, dict):
                        self._event(record)
                except (ValueError, RecursionError):
                    continue
        self.file = info

    def snapshot(self, now, info):
        """按当前秒数 now 和文件信息 info 返回本轮快照，无活动时返回空。"""
        self.read(info)
        if not self.state or not self.since:
            return None
        if self.state not in ('working', 'question') and now - self.ended >= FINISHED:
            return None
        return dict(provider='codex', session=self.session, project=self.project,
                    state=self.state, since=self.since)


class Codex:
    """用线程索引找出跨日恢复的旧会话，并跟踪当天尚未入库的新会话。"""

    def __init__(self, home):
        self.home = home
        self.files = {}
        self.version = None  # 数据库或 WAL 改变时才重新查询索引
        self.days = None  # 新建会话文件时才重新扫描目录

    def sessions(self, now):
        """返回近期用户会话，跳过自动审核、后台整理及滚动中的损坏文件。"""
        root = self.home / 'sessions'
        db = self.home / 'state_5.sqlite'
        today = datetime.fromtimestamp(now)
        days = [root / day.strftime('%Y/%m/%d') for day in (today, today - timedelta(days=1))]
        version = stamp(db), stamp(Path(str(db) + '-wal'))
        paths = set()
        if version != self.version:
            if version[0]:
                try:
                    rows = query(db, 'SELECT rollout_path FROM threads WHERE archived=0 AND updated_at>=? '
                                 'ORDER BY updated_at DESC LIMIT 64', (now - SILENCE,))
                    for (name,) in rows:
                        if isinstance(name, str) and Path(name).is_relative_to(root) and '..' not in Path(name).parts:
                            paths.add(Path(name))
                except sqlite3.Error:
                    version = None
            self.version = version
        directories = [(day, stamp(day)) for day in days]
        if self.days != directories:
            for day in days:
                paths.update(day.glob('rollout-*.jsonl'))
            self.days = directories
        for path in paths:
            if path.match('rollout-*.jsonl') and path not in self.files and not path.is_symlink():
                self.files[path] = Rollout(path)
        for path, rollout in list(self.files.items()):
            try:
                info = stamp(path)
                if not info or info[1] // 10**9 < now - SILENCE:
                    del self.files[path]
                elif item := rollout.snapshot(now, info):
                    yield item
            except (OSError, ValueError, RecursionError):
                continue


class Antigravity:
    """只查桌面端会话摘要中的状态和时间，子会话以各自的会话 ID 计数。"""

    def __init__(self, path):
        self.path = path
        self.version = None
        self.rows = []
        self.active = {}  # 保存首次观察到的开始时间，后台步骤不能重置计时

    def sessions(self, now):
        """返回运行中及刚刚结束的任务，仍有后台工作的空闲状态保持运行。"""
        version = stamp(self.path), stamp(Path(str(self.path) + '-wal'))
        if not version[0]:
            self.rows, self.version = [], None
        elif self.version != version:
            try:
                self.rows = query(self.path, '''
                    SELECT conversation_id, status, not_fully_idle, killed,
                           last_user_input_time, last_modified_time, workspace_uris
                    FROM conversation_summaries WHERE last_modified_time >= ?
                    ORDER BY last_modified_time DESC LIMIT 64
                ''', (datetime.fromtimestamp(now - SILENCE, timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),))
                self.version = version
            except sqlite3.Error:
                pass
        visible = {}
        for sid, status, busy, killed, started, modified, workspaces in self.rows:
            when = timestamp(modified)
            if not isinstance(sid, str) or now - when > SILENCE:
                continue
            if killed or status == 'CASCADE_RUN_STATUS_CANCELING':
                state = 'stopped'
            elif busy or status in ('CASCADE_RUN_STATUS_RUNNING', 'CASCADE_RUN_STATUS_BUSY'):
                state = 'working'
            elif status == 'CASCADE_RUN_STATUS_IDLE':
                state = 'done'
            else:
                continue
            since = timestamp(started)
            if since <= 0:
                since = self.active.get(sid, (when, None))[0]
            if state != 'working':
                if now - when >= FINISHED or sid not in self.active:
                    continue
                if self.active[sid][1] == 'stopped':
                    state = 'stopped'
            visible[sid] = (since, state)
            try:
                uri = json.loads(workspaces)[0]
                name = project(unquote(urlsplit(uri).path))
            except (IndexError, TypeError, ValueError, KeyError, AttributeError):
                name = ''
            yield dict(provider='agy', session=sid[:100], project=name, state=state, since=since)
        self.active = visible


def watch(providers):
    """每秒检查启用的数据源，只在快照变化时输出，扩展关闭管道即退出。"""
    sources = []
    if 'codex' in providers:
        sources.append(Codex(Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').absolute()))
    if 'agy' in providers:
        sources.append(Antigravity(Path.home() / '.gemini/antigravity/conversation_summaries.db'))
    previous = None
    while True:
        now = int(time.time())
        items = [item for source in sources for item in source.sessions(now)]
        items.sort(key=lambda item: (item['provider'], item['session']))
        if previous != items:
            print(json.dumps(items, ensure_ascii=True), flush=True)
            previous = items
        if select.select([sys.stdin], [], [], 1)[0]:
            return


if __name__ == '__main__':
    watch(sys.argv[1:])
