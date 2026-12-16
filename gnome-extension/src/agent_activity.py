# SPDX-License-Identifier: GPL-3.0-or-later
"""只读跟踪本机 Codex 和 Antigravity，会话变化时向 Isle 输出一行 JSON。"""

import json
import os
import re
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
POLL_SECONDS = 1
COALESCE_SECONDS = 0.025

# 旧版日志只记录调用和返回。新版的 exec/wait 是外层包装，实际操作见 item_completed。
TOOLS = {
    'exec_command': 'command', 'shell': 'command',
    'shell_command': 'command', 'local_shell': 'command', 'write_stdin': 'command',
    'apply_patch': 'edit', 'read_file': 'read', 'list_dir': 'read',
    'grep_files': 'search', 'search_files': 'search',
    'web_search': 'web', 'web_search_preview': 'web', 'view_image': 'image',
    'update_plan': 'plan', 'request_user_input': 'question', 'request_user_input_async': 'question',
}
OUTPUT_ID = re.compile(rb'"call_id"\s*:\s*"([a-zA-Z0-9_-]{1,160})"')


def short_text(value, limit=60):
    """限制桌面上可见的文本，清除换行和双向文本控制符。"""
    if not isinstance(value, str):
        return ''
    clean = ''.join(c for c in ' '.join(value.split()) if c.isprintable())
    return clean[:limit - 1] + '…' if len(clean) > limit else clean


def codex_title(value):
    """会话命名之前，标题可能先列出附件路径，只取请求部分。"""
    if not isinstance(value, str):
        return ''
    if value.startswith('# Files mentioned by the user:'):
        value = value.partition('## My request:')[2]
    return short_text(value, 80)


def timestamp(value, scale=1):
    """将秒数或 ISO 时间转为 Unix 时间。并发进度按毫秒排序。"""
    try:
        if isinstance(value, str):
            instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=timezone.utc)
            value = instant.timestamp()
        return int(float(value) * scale)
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


class Activity:
    """独立跟踪本轮最近的动作和最新一段公开进度。"""

    def __init__(self, details):
        self.details = details
        self.calls = {}
        self.latest = {}
        self.summary = ''
        self.commentary = ''
        self.commentary_at = 0

    def progress(self, data, when):
        """只接收对话中可见的中途说明，保留段落。工具的开始和结束不会覆盖它。"""
        if not self.details or data.get('phase') != 'commentary':
            return
        content = data.get('content')
        if isinstance(content, list):
            parts = [part['text'] for part in content if isinstance(part, dict)
                     and part.get('type') in (None, 'Text', 'text', 'output_text')
                     and isinstance(part.get('text'), str)]
            value = '\n'.join(parts)
        else:
            value = data.get('message') or data.get('text')
        if not isinstance(value, str):
            return
        text = '\n'.join(''.join(c for c in line.expandtabs(4) if c.isprintable()).rstrip()
                         for line in value.splitlines()).strip()
        # 同一段话可能同时写入 item_completed 和 response_item，只按首次出现排序。
        if text and text != self.commentary:
            self.commentary = text
            self.commentary_at = timestamp(when, 1000)

    def action(self, phase, completed, detail='', count=0):
        self.latest = dict(phase=phase, completed=completed)
        if count:
            self.latest['count'] = count
        if self.details and detail:
            self.latest['detail'] = short_text(detail)

    def item(self, item, completed):
        if not isinstance(item, dict):
            return
        kind = item.get('type')
        # 同一调用也可能有一对 response_item，不能让随后到达的普通返回值抹掉文件数等详情。
        call = item.get('id')
        if completed and isinstance(call, str):
            self.calls.pop(call, None)
        if kind in ('CommandExecution', 'commandExecution'):
            commands = item.get('parsed_cmd') or item.get('commandActions')
            last = commands[-1] if isinstance(commands, list) and commands else None
            action = last.get('type') if isinstance(last, dict) else None
            if action in ('read', 'list_files', 'listFiles'):
                name = last.get('name')
                self.action('read', completed, name.replace('\\', '/').split('/')[-1] if isinstance(name, str) else '')
            elif action == 'search':
                self.action('search', completed, last.get('query'))
            else:
                self.action('command', completed)
        elif kind in ('FileChange', 'fileChange'):
            changes = item.get('changes')
            count = len(changes) if isinstance(changes, (dict, list)) else 0
            if item.get('status') in ('failed', 'declined'):
                self.action('unchanged', True)
            else:
                self.action('edit', completed, count=count)
        elif kind in ('WebSearch', 'webSearch', 'web_search_call'):
            action = item.get('action')
            query_text = item.get('query') or (action.get('query') if isinstance(action, dict) else '')
            self.action('web', completed, query_text)
        elif kind in ('McpToolCall', 'mcpToolCall', 'DynamicToolCall', 'dynamicToolCall'):
            tool = item.get('tool')
            if tool == 'update_running_summary':
                args = item.get('arguments')
                if (self.details and completed and isinstance(args, dict)
                        and item.get('server', item.get('namespace')) in (None, 'codex_app')
                        and item.get('success', True) and item.get('status') != 'failed'):
                    self.summary = short_text(args.get('summary'), 50)
            else:
                self.action('tool', completed, tool)

    def response(self, data):
        kind, call = data.get('type'), data.get('call_id')
        if kind == 'web_search_call':
            self.item(data, data.get('status') != 'in_progress')
        elif not isinstance(call, str):
            return
        elif kind in ('function_call', 'custom_tool_call'):
            name = data.get('name')
            if isinstance(name, str) and name not in ('exec', 'wait', 'update_running_summary'):
                self.calls[call] = TOOLS.get(name, 'tool')
        elif kind in ('function_call_output', 'custom_tool_call_output'):
            self.finish(call)

    def finish(self, call):
        phase = self.calls.pop(call, None)
        if phase and phase != 'question':
            self.action(phase, True)

    def snapshot(self):
        if 'question' in self.calls.values():
            return {'state': 'question'}
        if self.summary:
            return {'phase': 'thinking', 'detail': self.summary}
        if self.calls:
            return {'phase': next(reversed(self.calls.values()))}
        if self.latest:
            return self.latest
        return {'phase': 'thinking'}


class Rollout:
    """跟踪单个 Codex 会话的本轮状态，不保存命令、工具输出或推理内容。"""

    def __init__(self, path, details=False):
        self.path = path
        self.details = details
        self.offset = 0  # 最后一条完整记录的结束位置
        self.file = None
        self.session = None
        self.turn = None  # 排除迟到的上一轮结束事件
        self.activity = Activity(details)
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
                self.turn = turn
                self.activity = Activity(self.details)
                self.since = timestamp(data.get('started_at')) or when
                self.state = 'working'
            elif turn and self.turn and self.turn != turn:
                return
            elif kind in ('task_complete', 'turn_aborted', 'task_failed'):
                self.ended = when
                self.state = {'task_complete': 'done', 'turn_aborted': 'stopped', 'task_failed': 'failed'}[kind]
                self.activity = Activity(self.details)
            elif self.state == 'working' and kind in ('item_started', 'item_completed'):
                item = data.get('item')
                self.activity.item(item, kind == 'item_completed')
                if (kind == 'item_completed' and isinstance(item, dict)
                        and item.get('type') in ('AgentMessage', 'agentMessage')):
                    self.activity.progress(item, record.get('timestamp'))
            elif self.state == 'working' and kind == 'agent_message':
                self.activity.progress(data, record.get('timestamp'))
        elif record.get('type') == 'response_item' and self.state == 'working':
            if kind == 'message':
                if (data.get('role') == 'assistant' and data.get('status') in (None, 'completed')
                        and data.get('turn_id') in (None, self.turn)):
                    self.activity.progress(data, record.get('timestamp'))
            else:
                self.activity.response(data)

    def read(self, info):
        """按文件标识和大小增量读取，截断或替换后从头识别会话。"""
        if info == self.file:
            return
        if self.file and (self.file[0] != info[0] or info[2] <= self.file[2]):
            self.__init__(self.path, self.details)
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
                    prefix = line[:512]
                    while line and not line.endswith(b'\n'):
                        line = stream.readline(MAX_LINE)
                    if not line:
                        break
                    if b'call_output"' in prefix and (match := OUTPUT_ID.search(prefix)):
                        self.activity.finish(match[1].decode('ascii'))
                    self.offset = stream.tell()
                    continue
                self.offset = stream.tell()
                # 工具返回值只需匹配调用 ID。大段命令输出和图片不必反序列化。
                prefix = line[:256]
                if b'call_output"' in prefix and (match := OUTPUT_ID.search(prefix)):
                    self.activity.finish(match[1].decode('ascii'))
                    continue
                if b'item_completed' in prefix and (b'"Reasoning"' in prefix or b'"UserMessage"' in prefix):
                    continue
                message = self.details and b'"response_item"' in prefix and b'"message"' in prefix
                if not message and not any(key in prefix for key in (
                        b'task_started', b'task_complete', b'turn_aborted', b'task_failed',
                        b'function_call', b'custom_tool_call', b'web_search_call',
                        b'item_started', b'item_completed', b'agent_message')):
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
        if self.state != 'working' and now - self.ended >= FINISHED:
            return None
        item = dict(provider='codex', session=self.session, project=self.project,
                    state=self.state, since=self.since)
        if self.state == 'working':
            item.update(self.activity.snapshot())
            if self.activity.commentary:
                item.update(commentary=self.activity.commentary, commentaryAt=self.activity.commentary_at)
        return item


class LogWatcher:
    """inotify 只负责唤醒，所有数据仍由同一个增量读取器检查。"""

    # IN_MODIFY | IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE |
    # IN_DELETE_SELF | IN_MOVE_SELF | IN_ONLYDIR
    MASK = 0x002 | 0x040 | 0x080 | 0x100 | 0x200 | 0x400 | 0x800 | 0x01000000

    def __init__(self):
        self.fd = None
        self.directories = {}

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.directories = {}

    def sync(self, paths):
        """日期切换、跨日会话恢复或目录被替换时，重建少量目录监听。"""
        if sys.platform != 'linux':
            return
        directories = {path: info[0] for path in paths if (info := stamp(path))}
        if directories == self.directories:
            return
        self.close()
        if not directories:
            return
        try:
            # 使用系统 libc，不要求安装额外的 Python 包或 inotifywait。
            import ctypes
            libc = ctypes.CDLL(None)
            fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
            if fd < 0:
                return
            self.fd = fd
            for path, inode in directories.items():
                if libc.inotify_add_watch(fd, os.fsencode(path), self.MASK) >= 0:
                    self.directories[path] = inode
            if not self.directories:
                self.close()
        except (ImportError, AttributeError, OSError):
            self.close()

    def wait(self, timeout):
        """标准输入关闭即退出。合并短时间内的写入，超时或通知丢失时照常轮询。"""
        if self.fd is None:
            return bool(select.select([sys.stdin], [], [], timeout)[0])
        ready = select.select([sys.stdin, self.fd], [], [], timeout)[0]
        if sys.stdin in ready:
            return True
        if self.fd in ready:
            if select.select([sys.stdin], [], [], COALESCE_SECONDS)[0]:
                return True
            try:
                # 不依赖逐条事件或文件名，队列溢出也会唤醒全量状态检查。
                os.read(self.fd, 65536)
            except OSError:
                self.close()
        return False


class Codex:
    """用线程索引找出跨日恢复的旧会话，并跟踪当天尚未入库的新会话。"""

    def __init__(self, home, details=False):
        self.home = home
        self.details = details
        self.titles = {}
        self.files = {}
        self.version = None  # 数据库或 WAL 改变时才重新查询索引
        self.days = None  # 新建会话文件时才重新扫描目录

    def watch_dirs(self):
        """监听最近两天和仍活跃的旧会话目录。当天目录尚未建立时等待上级目录变化。"""
        paths = {path.parent for path in self.files}
        paths.update(day for day, info in self.days if info)
        today, info = self.days[0]
        if not info:
            for parent in today.parents:
                if parent.is_dir():
                    paths.add(parent)
                    break
                if parent == self.home:
                    break
        return paths

    def _threads(self, db, since):
        """新索引中 name 是生成或重命名的会话名，title 常为首条提问。按可用列兼容旧版。"""
        title = 'NULL'
        if self.details:
            columns = {row[1] for row in query(db, 'PRAGMA table_info(threads)')}
            if 'title' in columns:
                title = 'substr(title, 1, 2048)'
            if 'name' in columns:
                title = f"coalesce(nullif(trim(substr(name, 1, 80)), ''), {title})"
        return query(db, f'SELECT rollout_path, {title} FROM threads WHERE archived=0 AND updated_at>=? '
                     'ORDER BY updated_at DESC LIMIT 64', (since,))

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
                    for name, title in self._threads(db, now - SILENCE):
                        if isinstance(name, str) and Path(name).is_relative_to(root) and '..' not in Path(name).parts:
                            paths.add(Path(name))
                            if self.details:
                                self.titles[Path(name)] = codex_title(title)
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
                self.files[path] = Rollout(path, self.details)
        for path, rollout in list(self.files.items()):
            try:
                info = stamp(path)
                if not info or info[1] // 10**9 < now - SILENCE:
                    del self.files[path]
                    self.titles.pop(path, None)
                elif item := rollout.snapshot(now, info):
                    if self.titles.get(path):
                        item['title'] = self.titles[path]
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
    """日志通知立即触发 Codex 检查，定时轮询独立兜底，扩展关闭管道即退出。"""
    codex = agy = None
    if 'codex' in providers:
        home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').absolute()
        codex = Codex(home, details='--codex-details' in providers)
    if 'agy' in providers:
        agy = Antigravity(Path.home() / '.gemini/antigravity/conversation_summaries.db')
    previous = None
    agy_items = []
    deadline = 0
    with closing(LogWatcher()) as watcher:
        while True:
            now = int(time.time())
            items = list(codex.sessions(now)) if codex else []
            if time.monotonic() >= deadline:
                deadline = time.monotonic() + POLL_SECONDS
                if agy:
                    agy_items = list(agy.sessions(now))
            if codex:
                watcher.sync(codex.watch_dirs())
            items.extend(agy_items)
            items.sort(key=lambda item: (item['provider'], item['session']))
            if previous != items:
                print(json.dumps(items, ensure_ascii=True), flush=True)
                previous = items
            if watcher.wait(max(0, deadline - time.monotonic())):
                return


if __name__ == '__main__':
    watch(sys.argv[1:])
