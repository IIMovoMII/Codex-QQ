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
  switch (item.state) {
    case 'unknown': return '先按时间查找 QQ 消息。发送结果尚未确认，请勿重复发送。';
    case 'failed': return '请检查机器人连接和接收会话，再查看诊断记录。';
    case 'pending': return '这条提醒正在等待投递。请确认助手和机器人在线，稍后刷新记录。';
    case 'terminated': return '投递已终止，助手不会自动重发。请在电脑上查看对应任务。';
    case 'sent': return '平台已确认发送。请在 QQ 聊天中查看消息，手机推送取决于设备设置。';
  }
}
