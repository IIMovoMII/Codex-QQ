<figure class="quote-guide" aria-label="QQ 引用操作示意">
  <figcaption>手机长按、电脑右键点开机器人消息，选择“引用”。</figcaption>
  <div class="guide-steps">
    <div class="guide-step"><span class="step-label">1 · 找到回复</span><div class="message-example">对话列表<br/><span>1　你的对话</span></div></div>
    <div class="guide-step"><span class="step-label">2 · 选择引用</span><div class="context-example"><span>复制</span><strong>引用</strong></div></div>
    <div class="guide-step"><span class="step-label">3 · 核对预览</span><div class="input-example"><span>引用 · 对话列表</span><strong>输入序号 1</strong></div></div>
  </div>
  <p>选中对话后，下一条正文要引用新返回的对话回执。每次操作都要重新引用。</p>
</figure>
<style>
  .quote-guide { container-type: inline-size; margin: 18px 0 0; padding: 16px; border: 1px solid var(--line); border-radius: 17px; background: var(--glass); }
  figcaption { font-size: 14px; font-weight: 650; margin-bottom: 13px; }
  .guide-steps { display: grid; grid-template-columns: 1fr .76fr 1.2fr; gap: 11px; }
  .guide-step { display: grid; grid-template-rows: auto 1fr; gap: 8px; min-width: 0; }
  .step-label { font-size: 13px; color: var(--ink-soft); }
  .message-example, .context-example, .input-example { border: 1px solid var(--line); border-radius: 12px; min-height: 78px; padding: 10px; background: var(--glass-raised); font-size: 12px; line-height: 1.7; }
  .message-example { background: var(--blue-wash); }
  .message-example span { color: var(--muted); }
  .context-example { display: grid; padding: 5px; }
  .context-example span, .context-example strong { padding: 4px 9px; }
  .context-example strong { border-radius: 8px; background: var(--blue-fill); color: white; }
  .input-example { display: grid; gap: 7px; }
  .input-example span { color: var(--muted); border-left: 2px solid var(--line-strong); padding-left: 7px; }
  .quote-guide p { font-size: 13px; color: var(--muted); line-height: 1.7; margin-top: 13px; }
  @container (max-width: 510px) {
    .guide-steps { grid-template-columns: 1fr; }
    .guide-step { grid-template-rows: auto; grid-template-columns: minmax(84px, .75fr) minmax(0, 1.25fr); align-items: center; }
    .message-example, .context-example, .input-example { min-height: 0; }
  }
</style>
