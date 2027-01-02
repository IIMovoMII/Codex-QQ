"""Explicit QQ creation wizard; selecting/filling/cancelling never creates a task."""
from __future__ import annotations

import uuid

from control_context import CommandContext
from control_result import CommandResult, confirmed, rejected

PROJECTLESS = {'id': None, 'name': '无项目', 'path': None}
KINDS = frozenset({'creation_projects', 'creation_prompt', 'creation_confirm'})


class CreationCommands:
    def __init__(self, context: CommandContext) -> None:
        self.ctx = context

    def card(self, kind: str, data: dict, text: str) -> str:
        return self.ctx.card(kind, data, text, ttl=600)

    def begin(self, source_thread_id: str, title: str) -> CommandResult:
        if title and (len(title) > 120 or any(ord(c) < 32 for c in title)):
            return rejected('可选标题须为不超过 120 字的单行文字。')
        entries = [dict(PROJECTLESS)] + self.ctx.backend.creation_projects(source_thread_id, self.ctx.connection)
        data = {'thread_id': source_thread_id, 'connection': self.ctx.connection,
                'title': title or None, 'entries': entries, 'offset': 0, 'wizard_id': uuid.uuid4().hex}
        return confirmed(self._projects(data))

    def _projects(self, data: dict) -> str:
        lines, shown = ['为新对话选择项目（此步不会创建或执行任务）'], []
        for row in data['entries']:
            name = row['name'].replace('\n', ' ')[:80]
            line = f"{data['offset'] + len(shown) + 1}. {name}"
            if len('\n'.join(lines)) + len(line) > 1350:
                break
            lines.append(line)
            shown.append(row)
        if not shown:
            raise ValueError('creation-project-list-too-large')
        remaining = data['entries'][len(shown):]
        lines.extend(['引用回复序号；取消则回复“取消”。', '已有对话只作原生调用来源，不会在里面执行新任务。'])
        if remaining:
            lines.append('引用回复“下一页”继续。')
        return self.card('creation_projects', {**data, 'entries': shown, 'remaining': remaining}, '\n'.join(lines))

    def quoted(self, ref: dict, text: str) -> CommandResult | None:
        kind, data = ref['kind'], ref['data']
        if kind not in KINDS:
            return None
        if data.get('connection') != self.ctx.connection:
            return rejected('创建向导来自旧连接，已过期。请重新开始；不会补执行。')
        operation_key = 'create:' + data['wizard_id']
        previous = self.ctx.previous(operation_key)
        if previous is not None:
            return previous
        if text == '取消':
            return self.ctx.once(operation_key,
                    lambda: {'reply': '已取消向导，没有创建对话或发送任务。旧向导卡片不再执行，请重新发送“新建对话”开始。', 'state': 'confirmed'})
        source = data.get('thread_id')
        # Creating a child needs the source's project/permission snapshot. A
        # durable reply can still send to its exact thread when the catalog is
        # temporarily stale, but a creation wizard must fail closed if its
        # origin can no longer be verified.
        if not source or not self.ctx.catalog.thread(source):
            return rejected(f'原生调用来源已不可用：本机对话目录中没有源对话 {source or "（缺少 thread ID）"}，'
                    '无法核对其项目归属。没有调用 create_thread，也没有创建新对话；请刷新“对话”列表后，从仍存在的对话重新开始。')
        if kind == 'creation_projects':
            if text == '下一页':
                if not data['remaining']:
                    return confirmed('这份项目列表没有下一页。')
                return confirmed(self._projects({**data, 'entries': data['remaining'],
                                       'offset': data['offset'] + len(data['entries'])}))
            index = int(text) - 1 - data['offset'] if text.isdecimal() else -1
            if not 0 <= index < len(data['entries']):
                return rejected('请引用这份项目列表回复序号，或回复“取消”。')
            project = data['entries'][index]
            content = f"新对话项目：{project['name']}\n引用本条填写首条任务（最多 4,000 字）。\n还未创建；下一步会展示确认。回复“取消”退出。"
            return confirmed(self.card('creation_prompt', {'thread_id': source, 'connection': self.ctx.connection,
                             'title': data['title'], 'project': project, 'wizard_id': data['wizard_id']}, content))
        if kind == 'creation_prompt':
            if not text or len(text) > 4000:
                return rejected('首条任务不能为空，最多 4,000 字；引用本条重新填写。')
            text.encode('utf-8', errors='strict')
            content = f"准备创建新对话\n项目：{data['project']['name']}\n标题：{data['title'] or '由 Codex 生成'}\n首条任务{'摘要' if len(text) > 850 else ''}：\n{text[:850]}"
            content += ('\n（这里只裁剪显示，提交时保留你填写的完整正文。）' if len(text) > 850 else '')
            content += '\n\n确认后立即创建并执行首条任务，会消耗模型额度。模型/档位/权限由原生入口解析，可能包含项目默认与来源权限继承；本程序不额外覆盖。\n引用回复“确认创建”才执行；回复“取消”不执行。'
            return confirmed(self.card('creation_confirm', {**data, 'prompt': text,
                             'operation_id': data['wizard_id']}, content))
        if text != '确认创建':
            return rejected('还未创建。请引用确认卡片回复完整的“确认创建”，或回复“取消”。')
        return self.ctx.once(operation_key, lambda: self._create(data))

    def _create(self, data: dict) -> dict:
        result = self.ctx.backend.create_thread(data['thread_id'], data['project'], data['prompt'],
                                             data['title'], self.ctx.connection, data['operation_id'])
        ident = result.get('thread_id')
        if not ident:
            return result
        # Never fabricate a title/project from a path. The confirmed native target
        # and user selection stay visible even if the local list has not refreshed.
        row = self.ctx.catalog.thread(ident)
        if row is None:
            row = {'id': ident, 'name': result.get('title') or data['title'] or '新对话（标题待刷新）',
                   'project_name': data['project']['name'] if data['project']['id'] else None}
        elif row.get('project_inferred') or row.get('project_unknown'):
            # A directory match cannot confirm or override the native target.
            row = {**row, 'project_name': data['project']['name'], 'project_unknown': False}
            result = {**result, 'reply': result['reply'] + '\n显示的是所选项目，本地归属待同步。请勿重复创建。'}
        elif data['project']['id'] not in (row.get('project_id'), row.get('project_backend_id', row.get('project_id'))):
            result = {**result, 'state': 'unknown', 'reply': f'新对话已创建，ID={ident}；本地目录的 project_id={row.get("project_id")} 与所选 project_id={data["project"]["id"]} 不一致。首条任务可能已开始，请核对该对话所属项目，不要重复创建。'}
        body = self.ctx.catalog.label(row) + '\n' + result['reply']
        settings = result.get('settings')
        if settings and settings.get('model') and settings.get('effort'):
            body += f"\n原生模型：{settings['model']}\n思考档位：{settings['effort']}"
        else:
            body += '\n设置尚未回读；引用本条回复“设置”核对实际模型、档位和权限。'
        body += '\n每次引用本条发送消息，操作的是新对话，不是原来的调用来源。'
        return {**result, 'reply': self.ctx.card('thread', {'thread_id': ident, 'connection': self.ctx.connection}, body)}
