"""Validated QQ command outcomes and public failure messages."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from desktop_control import DesktopControlError, public_error_code


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandResult:
    state: Literal['confirmed', 'rejected', 'unknown', 'cancelled']
    reply: str

    def __post_init__(self) -> None:
        if self.state not in ('confirmed', 'rejected', 'unknown', 'cancelled'):
            raise ValueError('invalid-command-state')
        if not isinstance(self.reply, str) or not self.reply.strip():
            raise ValueError('missing-command-reply')
        self.reply.encode('utf-8', errors='strict')

    @classmethod
    def from_record(cls, record: dict) -> CommandResult:
        return cls(state=record['state'], reply=record['reply'])


def confirmed(reply: str) -> CommandResult:
    return CommandResult(state='confirmed', reply=reply)


def rejected(reply: str) -> CommandResult:
    return CommandResult(state='rejected', reply=reply)


def unknown(reply: str) -> CommandResult:
    return CommandResult(state='unknown', reply=reply)


def _operation_label(text: str) -> str:
    command = text.strip().split(maxsplit=1)[0] if isinstance(text, str) and text.strip() else '指令'
    return {'继续': '发送新一轮', '发送': '发送新一轮', '/send': '发送新一轮',
            '引导': '引导当前任务', '暂停': '暂停当前任务', '停止': '暂停当前任务',
            '待办': '查看或回答待办', '审批': '查看或回答待办', '问题': '查看异步问题',
            '权限': '读取或修改权限', '压缩上下文': '压缩上下文', '压缩状态': '查询压缩状态',
            '分支': '创建分支', '确认分支': '创建分支', '改名': '修改对话标题',
            '删除': '删除队列条目', '队列': '读取待发送队列', '设置': '读取对话设置',
            '模型': '读取或修改模型', '思考档位': '读取或修改思考档位'}.get(command, 'QQ 指令')


def failure_result(error: Exception, text: str, *, dispatching: bool) -> CommandResult:
    """Report only known preflight failures as rejected after entering dispatch."""
    if isinstance(error, OSError):
        if dispatching:
            return unknown(f'处理这条 QQ 指令时连接或本地读写失败（{public_error_code(error)}）。'
                           '原生请求可能已到达，助手不会重放该事件。请先在目标对话核对。')
        return rejected(f'未调用 Desktop 控制接口：连接探测失败（{public_error_code(error)}）。'
                        '该指令已作废，不会在恢复后补执行；恢复 Codex 连接后重新发送。')
    operation = _operation_label(text)
    if isinstance(error, DesktopControlError):
        if 'contract' in str(error) or 'installation-mismatch' in str(error):
            return rejected('这项操作的原生接口格式已变化，未执行；其他兼容功能和通知继续可用。请更新 QQ 助手的接口适配；不需要固定 Codex 安装版本。')
        elif str(error).startswith('desktop-capability-source-'):
            return rejected('未执行：从当前 Desktop 进程的 resources/app.asar 中没有读到受支持的 IPC 方法版本表（desktop-capability-source-unavailable）。没有调用写入接口；请检查 Desktop 更新是否完整及助手适配。')
        elif str(error).startswith('native-app-tools-'):
            code = public_error_code(error)
            detail = {
                'native-app-tools-endpoint-unavailable': '没有找到属于当前 Desktop 进程且能返回 tools/list 的本机管道',
                'native-app-tools-read-unavailable': 'read_thread 没有返回成功结果',
                'native-app-tools-desktop-identity-mismatch': '本机工具服务的进程身份与当前 Desktop 不一致',
                'native-app-tools-invalid-catalog': 'tools/list 返回的工具目录格式无效',
                'native-app-tools-ambiguous-catalog': 'tools/list 有重复或无效的工具名',
                'native-app-tools-invalid-response': '工具 RPC 没有返回匹配请求 ID 的有效结果',
                'native-app-tools-rpc-error': '工具 RPC 返回 error 而非结果',
                'native-app-tools-invalid-content': '工具结果不是单条有效 JSON 对象',
            }.get(code, '本机工具服务预检失败')
            return rejected(f'未执行新操作：{detail}（{code}）。请运行助手 doctor 检查 Desktop/桥接连接；没有通过其他路径重发。')
        elif str(error).startswith('no-client-found') or str(error) in ('owner-mismatch', 'owner-changed-before-dispatch'):
            return rejected('无法连接该对话的当前窗口：聊天记录存在，但没有可响应的窗口所有者（未载入、切换窗口或正在重连）。请在电脑点开这个对话后重发；本条不会以后补执行。')
        elif str(error) == 'native-thread-target-unverified':
            return rejected('本机 Codex 无法核对引用中的对话。请发送“对话”选择本机目标。')
        elif str(error) == 'request-version-mismatch':
            return rejected('该操作的原生接口版本不匹配；不是聊天记录丢失，也不能靠换对话解决。未执行，请更新桥接适配。')
        elif str(error) in ('frame-too-large', 'frame-too-large-unrecoverable',
                            'bounded-snapshot-unavailable', 'snapshot-incomplete'):
            return rejected('Desktop follower 完整状态帧超过 8 MiB，且没有返回可用的 read_thread 最近轮次摘要；'
                              '本次指令未发送、未排队、未修改权限，也未调用压缩/分支/答复接口。检查目标对话是否仍由本机 Desktop 提供，再查助手日志中的读取错误码。')
        elif str(error).startswith('bounded-snapshot-'):
            code = public_error_code(error).removeprefix('bounded-snapshot-')
            messages = {
                'read-failed': 'read_thread 没有返回成功结果',
                'thread-identity-mismatch': 'read_thread 返回的 thread ID/host/kind 与引用目标不一致',
                'turn-page-invalid': '最近轮次分页结构不符合接口声明',
                'turn-status-unavailable': '最近轮次没有受支持的终态/运行态字段',
                'thread-status-unavailable': 'Desktop 未返回 idle/active 状态或 activeFlags 非空',
                'status-conflict': 'thread 状态与最近轮次状态互相矛盾',
                'working-directory-unavailable': '原生摘要没有返回该对话的工作目录',
            }
            return rejected(f'未执行：Desktop 完整状态帧超过 8 MiB，且 read_thread 摘要{messages.get(code, "校验失败（" + code + ")")}；本次没有发送消息或修改设置。恢复后重新读取目标对话。')
        else:
            code = public_error_code(error)
            if dispatching:
                return unknown(f'处理“{operation}”时 Desktop/本机返回错误码 {code}；原生请求可能已到达。'
                                  '本条事件不会重放。请检查目标对话实际状态，再决定是否发起新操作。')
            else:
                return rejected(f'未执行“{operation}”：Desktop 原生预检失败，错误码 {code}。'
                                  '没有进入写操作；请按错误码修复连接/接口后重试。')
    else:
        if dispatching:
            return unknown(f'处理“{operation}”时发生本机错误 {public_error_code(error)}；原生请求是否到达无法确认。'
                              '本事件不会重放。写操作先检查目标对话的实际状态，再决定是否发起新操作。')
        else:
            return rejected(f'“{operation}”未进入 Desktop 操作阶段；本机预检失败（{public_error_code(error)}）。'
                              '没有发送或修改设置，请查看助手日志后重试。')
