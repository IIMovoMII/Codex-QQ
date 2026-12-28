export interface Example {
  id: string;
  name: string;
  icon: string;
  hint: string;
  steps: { quote: string; message: string; result: string }[];
  note: string;
}

export const examples: Example[] = [
  {
    id: 'find', name: '找回对话', icon: 'search', hint: '查找并打开旧对话',
    steps: [
      { quote: '', message: '对话', result: '机器人列出最近 10 个对话，附项目、标题和状态。' },
      { quote: '对话列表', message: '1', result: '打开列表中的第 1 个对话。核对项目和标题，再用这条回执继续。' },
      { quote: '所选对话的回执', message: '设置', result: '查看该对话的模型、思考档位、权限和运行状态。' },
    ],
    note: '也可以直接发“搜索 登录”按标题查找，或发“项目”再引用项目卡片缩小范围。',
  },
  {
    id: 'reply', name: '继续任务', icon: 'chat', hint: '回复任务提醒或回执',
    steps: [
      { quote: '任务完成提醒或对话回执', message: '再检查一下刚才的改动', result: '对话空闲时开始新一轮。运行中收到的正文会加入 Codex 待发送队列。' },
      { quote: '对应的对话回执', message: '发送 暂停', result: '把“暂停”当作普通正文发送。命令字前加“发送 ”可以避免触发同名操作。' },
    ],
    note: '每次都重新引用目标，保留引用标识。新版 Codex 中已暂停的对话请回电脑续接。',
  },
  {
    id: 'queue', name: '查看队列', icon: 'list', hint: '核对消息是否已排队',
    steps: [
      { quote: '目标对话回执', message: '队列', result: '查看本机能核实的待发送消息。列表为空时，仍可到电脑查看最新消息。' },
      { quote: '带队列编号的发送回执', message: '状态', result: '查询这一条消息是否仍在排队或已进入对话。已排队仅表示已受理。' },
      { quote: '发送回执', message: '对话', result: '返回目标对话卡片。要继续发送正文，请引用返回的卡片。' },
    ],
    note: '结果未确认时先核对电脑，避免重复执行。新版 Codex 的暂停、引导和删除排队项在电脑上操作。',
  },
  {
    id: 'questions', name: '问题与审批', icon: 'help', hint: '分清哪些需要回电脑',
    steps: [
      { quote: '问题或审批提醒', message: '待办', result: '读取目标对话中的问题和审批请求，先核对请求内容与目标。' },
      { quote: '待办列表', message: '1', result: '查看第 1 项的要求。仅按当前卡片提示作答，过期或变化的请求需要重新查询。' },
    ],
    note: '异步问题、登录验证和额外授权请回电脑处理。请勿向机器人发送密码或验证码。',
  },
  {
    id: 'create', name: '新建对话', icon: 'message', hint: '选择项目并安排首条任务',
    steps: [
      { quote: '已有对话的回执', message: '新建对话 检查登录', result: '开始新建向导。引用项目列表回复序号，选择项目或无项目。' },
      { quote: '首条任务提示', message: '检查登录页的报错提示', result: '查看确认卡上的项目、标题和首条任务。' },
    ],
    note: '核对后引用确认卡回复“确认创建”才会创建对话并执行首条任务。回复“取消”可退出向导。',
  },
  {
    id: 'preferences', name: '对话设置', icon: 'sliders', hint: '查看模型、档位和权限',
    steps: [
      { quote: '目标对话回执', message: '设置', result: '读取目标对话的当前设置。信息缺失时请在电脑上核对。' },
      { quote: '目标对话回执', message: '模型', result: '获取可选模型列表。引用列表回复序号会修改后续轮次使用的模型。' },
      { quote: '目标对话回执', message: '思考档位', result: '查看该模型支持的档位。引用选项回复序号可修改档位。' },
      { quote: '目标对话回执', message: '权限', result: '查看可选权限。修改时请核对目标、操作范围和确认卡里的完整指令。' },
    ],
    note: '修改仅影响目标对话的后续轮次。在 QQ 里直接发送“帮助 设置”可查看说明。',
  },
];
