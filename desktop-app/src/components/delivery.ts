import type { Delivery } from '../bridge/contracts';

export function eventIcon(event: Delivery['event']) { return event === 'complete' ? 'success' : event === 'attention' ? 'info' : 'error'; }
export function toneFor(item: Delivery) { return item.event === 'complete' ? 'success' : item.event === 'attention' ? 'info' : 'danger'; }

export function needsReview(item: Delivery) {
  return item.state === 'unknown' || item.state === 'failed';
}

export function deliveryCounts(rows: Delivery[]) {
  return {
    all: rows.length,
    review: rows.filter(needsReview).length,
    pending: rows.filter(row => row.state === 'pending').length,
    sent: rows.filter(row => row.state === 'sent').length,
    terminated: rows.filter(row => row.state === 'terminated').length,
  };
}

export function guidance(item: Delivery) {
  if (item.holdReason === 'missing_binding') return '无法确认原接收人，提醒已保留在本机，不会自动发送。请在电脑上查看对应任务。';
  if (item.holdReason === 'original_binding') return '已暂停投递。监听器启动时只有核实原绑定与当前接收人一致，才会恢复这条提醒。';
  switch (item.state) {
    case 'unknown': return '发送结果未确认，助手不会自动重发。请按时间核对 QQ 聊天和电脑上的任务。';
    case 'failed': return '请检查机器人连接和接收会话，再查看诊断记录。';
    case 'pending': return '这条提醒正在等待投递。请确认助手和机器人在线，稍后刷新记录。';
    case 'terminated': return '投递已终止，助手不会自动重发。请在电脑上查看对应任务。';
    case 'sent': return '平台已确认发送。请在 QQ 聊天中查看消息，手机推送取决于设备设置。';
  }
}
